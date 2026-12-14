"""Python services exposed to the pywebview front end."""

from __future__ import annotations

import json
import re
import logging
from pathlib import Path
import threading

import cv2
import numpy as np
import webview

from modules.frame_mode import FrameMode
from modules.midi_converter import (
    estimate_bpm,
    note_onsets,
    set_bpm,
    HAND_COLORS, MidiConverter, build_display_masks, dim_frame, draw_badge, paint_keys,
)
from modules.midi_player import MidiPlaybackWorker
from modules.note_tools import Notes
from modules.video_analyzer import VideoAnalyzer
from modules.video_config import VideoConfig


logger = logging.getLogger(__name__)


def encode_frame(frame: np.ndarray) -> str:
    success, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if not success:
        raise RuntimeError("Could not encode the video preview frame.")
    import base64

    return "data:image/jpeg;base64," + base64.b64encode(encoded).decode("ascii")


class ConversionWorker(threading.Thread):
    def __init__(self, config: VideoConfig, destination: Path, time_signature: tuple[int, int],
                 preview: bool, stop_requested: threading.Event, on_progress, on_completed,
                 frame_range: tuple[int, int | None] = (0, None), bpm: float | None = None):
        super().__init__(name="video-midi-conversion", daemon=True)
        self.config = config
        self._destination = destination
        self.time_signature = time_signature
        self.preview = preview
        self.stop_requested = stop_requested
        self.on_progress = on_progress
        self.on_completed = on_completed
        self.frame_range = frame_range
        self.bpm = bpm

    def run(self) -> None:
        converter = None
        try:
            start, end = self.frame_range
            converter = MidiConverter(self.config, generate_masks=self.preview, time_signature=self.time_signature,
                                      start_frame=start, end_frame=end)
            total = max(1, int(converter.frames_total) - start)
            update_interval = max(1, total // 100)
            self.on_progress(start, 0, total, 0, 0, "")

            while not converter.is_completed and not self.stop_requested.is_set():
                frame = converter.process_frame()
                position = int(converter.frame_num)
                current = min(total, position - start)
                preview_url = ""
                if self.preview and frame is not None and current % 3 == 0:
                    preview_url = encode_frame(frame)
                if current % update_interval == 0 or current >= total or preview_url:
                    self.on_progress(
                        position,
                        current,
                        total,
                        converter.note_on_counts["left"],
                        converter.note_on_counts["right"],
                        preview_url,
                    )

            if self.stop_requested.is_set():
                self.on_completed(False, "Conversion stopped.", "", 0)
                return

            converter.finish()
            total_notes = converter.total_notes_detected
            if total_notes == 0:
                self.on_completed(
                    False,
                    "No notes were detected. Review the keyboard crop and sampled colors.",
                    "",
                    0,
                )
                return

            bpm = self.bpm or estimate_bpm(note_onsets(converter.mid)) or MidiConverter.SOURCE_BPM
            set_bpm(converter.mid, bpm)
            converter.save(self._destination)
            message = (
                f"{total_notes} notes saved (left {converter.note_on_counts['left']}, "
                f"right {converter.note_on_counts['right']}) at {bpm:g} BPM."
            )
            self.on_completed(True, message, str(self._destination), bpm)
        except Exception as error:
            logger.exception("MIDI conversion failed")
            self.on_completed(False, f"Conversion failed: {error}", "", 0)
        finally:
            if converter is not None:
                converter.cap.release()


class WebBackend:
    """Stateful Python API called from the local WebView."""

    COLOR_KEYS = ("left_black", "left_white", "right_black", "right_white")

    def __init__(self):
        self._window = None
        self._video_path: Path | None = None
        self._capture: cv2.VideoCapture | None = None
        self._current_frame: np.ndarray | None = None
        self._current_frame_number = 0
        self._frame_count = 0
        self._fps = 0.0
        self._contours: list[np.ndarray] = []
        self._key_types: list[str] = []
        self._display_masks: list[np.ndarray] = []
        self._selected_midi_note: int | None = None
        self._key_colors: dict[str, tuple[int, int, int]] = {}
        self._destination: Path | None = None
        self._mode = FrameMode.IDLE
        self._conversion_worker: ConversionWorker | None = None
        self._stop_conversion = threading.Event()
        self._midi_worker: MidiPlaybackWorker | None = None
        self._lock = threading.RLock()

    def _set_window(self, window) -> None:
        self._window = window

    def _emit(self, event: str, payload: dict) -> None:
        if self._window is None:
            return
        script = (
            "window.dispatchEvent(new CustomEvent(%s, {detail: %s}));"
            % (json.dumps(event), json.dumps(payload, ensure_ascii=False))
        )
        try:
            self._window.evaluate_js(script)
        except Exception:
            logger.debug("WebView is not ready for event %s", event, exc_info=True)

    def _status(self, message: str, kind: str = "info") -> None:
        self._emit("backend:stateChanged", {"message": message, "kind": kind})

    def get_initial_state(self) -> dict:
        if self._video_path is None:
            return {"message": "Open a video to start.", "kind": "info"}
        return {
            "message": f"Loaded {self._video_path.name}.",
            "kind": "success",
            "video": self._video_path.name,
            "frames": self._frame_count,
            "fps": self._fps,
        }

    def open_video(self):
        if self._window is None:
            self._status("The video picker is not ready. Restart the app.", "error")
            return None
        selected = self._window.create_file_dialog(
            webview.FileDialog.OPEN,
            directory=str(Path.home() / "Downloads"),
            file_types=("Video files (*.mp4;*.mov;*.mkv;*.avi;*.webm)",),
        )
        if selected:
            self.load_video(selected[0])
            return selected[0]
        return None

    def open_url(self, url: str):
        """Download a YouTube video (in a thread) and load it."""
        url = (url or "").strip()
        if not re.match(r"^https?://(www\.|m\.|music\.)?(youtube\.com|youtu\.be)/", url):
            self._status("Paste a youtube.com or youtu.be link.", "error")
            return False
        threading.Thread(target=self._download, args=(url,), name="youtube-download", daemon=True).start()
        return True

    def _download(self, url: str) -> None:
        import yt_dlp

        folder = Path.home() / "Downloads" / "Piano Tutorial to MIDI"
        folder.mkdir(parents=True, exist_ok=True)

        def progress(info):
            if info.get("status") == "downloading":
                total = info.get("total_bytes") or info.get("total_bytes_estimate") or 0
                done = info.get("downloaded_bytes") or 0
                percent = f" {done * 100 // total}%" if total else ""
                self._status(f"Downloading video…{percent}", "info")

        options = {
            # Only the picture matters, so take a video-only H.264 stream: OpenCV reads it
            # and nothing needs ffmpeg to merge audio in.
            "format": "bestvideo[vcodec^=avc1][height<=1080]/bestvideo[ext=mp4][height<=1080]/best[height<=1080]",
            "js_runtimes": {"node": {}},  # YouTube needs a JS runtime to list every format
            "outtmpl": str(folder / "%(title).80s [%(id)s].%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "progress_hooks": [progress],
        }
        self._status("Downloading video…", "info")
        try:
            with yt_dlp.YoutubeDL(options) as downloader:
                info = downloader.extract_info(url, download=True)
                path = downloader.prepare_filename(info)
        except Exception as error:
            logger.exception("YouTube download failed")
            self._status(f"Could not download the video: {error}", "error")
            return
        self.load_video(path)

    def cancel_conversion(self):
        if self._conversion_worker is not None and self._conversion_worker.is_alive():
            self._stop_conversion.set()
            self._status("Stopping…", "info")
            return True
        return False

    def load_video(self, file_path: str):
        path = Path(file_path).expanduser().resolve()
        capture = cv2.VideoCapture(str(path))
        if not capture.isOpened():
            capture.release()
            self._status("Could not open that video. Choose another file.", "error")
            return False

        with self._lock:
            if self._capture is not None:
                self._capture.release()
            self._capture = capture
            self._video_path = path
            self._frame_count = max(1, int(capture.get(cv2.CAP_PROP_FRAME_COUNT)))
            self._fps = capture.get(cv2.CAP_PROP_FPS) or 30.0
            self._current_frame_number = 0
            self._contours.clear()
            self._key_types.clear()
            self._display_masks.clear()
            self._key_colors.clear()
            self._selected_midi_note = None
            self._destination = None
        self._emit("backend:videoReady", {"name": path.name, "frames": self._frame_count, "fps": self._fps})
        self._status("Find a frame where the keyboard is clear, then drag over the keys.", "info")
        self.seek_frame(0)
        return True

    def seek_frame(self, frame_number: int):
        with self._lock:
            if self._capture is None:
                return
            frame_number = max(0, min(self._frame_count - 1, int(frame_number)))
            self._capture.set(cv2.CAP_PROP_POS_FRAMES, frame_number)
            ok, frame = self._capture.read()
            if not ok or frame is None:
                self._status("Could not read this video frame.", "error")
                return
            self._current_frame = frame
            self._current_frame_number = frame_number
        self._show_current_frame()

    def _show_current_frame(self) -> None:
        """Send the current frame, with identified keys painted like the live detection."""
        frame = self._current_frame
        if frame is None:
            return
        # Color sampling needs the real key colors, so skip the highlight there.
        if self._display_masks and self._mode != FrameMode.COLOR_PICK:
            frame = dim_frame(frame)
            whites = [m for m, kind in zip(self._display_masks, self._key_types) if kind == "W"]
            blacks = [m for m, kind in zip(self._display_masks, self._key_types) if kind == "B"]
            paint_keys(frame, whites, HAND_COLORS["right"], outline_each=True)
            paint_keys(frame, blacks, HAND_COLORS["left"], outline_each=True)
            draw_badge(frame, "KEYBOARD", [
                (f"WHITE: {len(whites)}", HAND_COLORS["right"]),
                (f"BLACK: {len(blacks)}", HAND_COLORS["left"]),
            ])
        height, width = frame.shape[:2]
        self._emit("backend:frameReady", {
            "data": encode_frame(frame), "frame": self._current_frame_number, "width": width, "height": height
        })

    def set_mode(self, mode: str):
        if mode not in (FrameMode.FRAME_SELECT.name, FrameMode.COLOR_PICK.name, FrameMode.IDLE.name):
            return False
        previous = self._mode
        self._mode = FrameMode[mode]
        if self._display_masks and FrameMode.COLOR_PICK in (previous, self._mode) and previous != self._mode:
            self._show_current_frame()
        if mode == FrameMode.FRAME_SELECT.name:
            self._status("Drag over the keys.", "info")
        elif mode == FrameMode.COLOR_PICK.name:
            self._status("Click a lit key in the video.", "info")
        return True

    def analyze_selection(self, left: float, top: float, right: float, bottom: float):
        if self._current_frame is None:
            self._status("Open a video first.", "error")
            return False
        height, width = self._current_frame.shape[:2]
        x1 = max(0, min(width - 1, round(min(left, right) * width)))
        x2 = max(0, min(width, round(max(left, right) * width)))
        y1 = max(0, min(height - 1, round(min(top, bottom) * height)))
        y2 = max(0, min(height, round(max(top, bottom) * height)))
        analyzer = VideoAnalyzer(width=width, height=height)
        analyzer.set_frame(self._current_frame)
        detected, start_note, feedback = analyzer.detect_contours((x1, y1), (x2, y2))
        self._contours = [item.contour for item in detected]
        self._key_types = [item.key_type for item in detected]
        self._display_masks = build_display_masks(self._contours, self._current_frame.shape)
        rectangles = []
        for item in detected:
            x, y, w, h = cv2.boundingRect(item.contour)
            rectangles.append({"x": x / width, "y": y / height, "width": w / width, "height": h / height, "type": item.key_type})
        note_name = start_note.name if start_note is not None else ""
        message, success = feedback
        self._emit("backend:selectionReady", {
            "rectangles": rectangles,
            "detectedNote": note_name,
            "feedback": {"message": message, "success": success},
        })
        self._mode = FrameMode.IDLE
        self._show_current_frame()
        self._status(message, "success" if success else "warning")
        return success

    def sample_color(self, key_name: str, x: float, y: float):
        if self._current_frame is None or key_name not in self.COLOR_KEYS:
            return None
        height, width = self._current_frame.shape[:2]
        px = max(0, min(width - 1, round(x * width)))
        py = max(0, min(height - 1, round(y * height)))
        patch = self._current_frame[max(0, py - 3):py + 4, max(0, px - 3):px + 4].reshape(-1, 3)
        blue, green, red = [int(value) for value in np.median(patch, axis=0)]
        color = (red, green, blue)
        self._key_colors[key_name] = color
        color_hex = "#%02x%02x%02x" % color
        self._emit("backend:colorReady", {"key": key_name, "color": color_hex})
        self._status(f"{key_name.replace('_', ' ').capitalize()}: {color_hex.upper()}", "success")
        return color_hex

    def set_start_note(self, midi_note: str):
        try:
            note = int(midi_note)
        except (TypeError, ValueError):
            self._selected_midi_note = None
            return False
        if not 0 <= note <= 119:
            self._status("Choose a start note from C-1 through B8.", "error")
            return False
        self._selected_midi_note = note
        self._status(f"First key: {self._note_label(note)}", "success")
        return True

    @staticmethod
    def _note_label(midi_note: int) -> str:
        pitch_names = [note.name for note in Notes]
        return f"{pitch_names[midi_note % 12]}{midi_note // 12 - 1}"

    def choose_destination(self):
        if self._window is None:
            self._status("The save dialog is not ready. Restart the app.", "error")
            return None
        selected = self._window.create_file_dialog(
            webview.FileDialog.SAVE,
            directory=str(Path.home() / "Downloads"),
            save_filename="output.mid",
            file_types=("MIDI files (*.mid)",),
        )
        if selected:
            destination = Path(selected[0])
            if destination.suffix.lower() != ".mid":
                destination = destination.with_suffix(".mid")
            self._destination = destination
            self._emit("backend:destinationReady", {"path": str(destination)})
            return str(destination)
        return None

    def convert(self, time_signature: str, preview: bool, start_frame: int = 0, end_frame: int | None = None,
                bpm: float | None = None):
        if self._conversion_worker is not None and self._conversion_worker.is_alive():
            return False
        if self._video_path is None or not self._video_path.is_file():
            self._status("Choose a video before converting.", "error")
            return False
        if not self._contours:
            self._status("Select and identify the keyboard before converting.", "error")
            return False
        if any(name not in self._key_colors for name in self.COLOR_KEYS):
            self._status("Sample all four pressed-key colors first.", "error")
            return False
        if self._selected_midi_note is None:
            self._status("Select the detected starting note and octave first.", "error")
            return False
        if self._destination is None:
            self._status("Choose where to save the MIDI first.", "error")
            return False
        try:
            numerator, denominator = [int(value) for value in time_signature.split("/")]
            if numerator <= 0 or denominator <= 0:
                raise ValueError
        except (TypeError, ValueError):
            self._status("Choose a valid time signature.", "error")
            return False

        try:
            bpm = float(bpm) if bpm not in (None, "") else None
            if bpm is not None and not 20 <= bpm <= 400:
                raise ValueError
        except (TypeError, ValueError):
            self._status("Tempo must be between 20 and 400 BPM, or empty for auto.", "error")
            return False

        start = max(0, min(self._frame_count - 1, int(start_frame or 0)))
        end = None if end_frame is None else max(start + 1, min(self._frame_count, int(end_frame)))
        config = VideoConfig(
            video_file=self._video_path,
            key_contours=self._contours,
            key_colors=self._key_colors,
            midi_start_note=self._selected_midi_note,
        )
        config.to_yaml(Path(__file__).resolve().parent.parent / "config.yaml")
        self._stop_conversion.clear()
        self._conversion_worker = ConversionWorker(
            config,
            self._destination,
            (numerator, denominator),
            preview,
            self._stop_conversion,
            self._conversion_progress,
            self._conversion_finished,
            (start, end),
            bpm,
        )
        self._conversion_worker.start()
        self._status("Converting…", "info")
        return True

    def _conversion_progress(self, frame: int, done: int, total: int, left: int, right: int, preview: str):
        self._emit("backend:progressUpdated", {
            "frame": frame, "done": done, "total": total, "left": left, "right": right, "preview": preview
        })

    def _conversion_finished(self, success: bool, message: str, path: str, bpm: float):
        self._emit("backend:conversionFinished", {
            "success": success, "message": message, "path": path, "bpm": bpm
        })
        self._status(message, "success" if success else "error")
        self._conversion_worker = None

    def play_midi(self):
        if self._destination is None or not self._destination.is_file():
            self._status("Convert the video before starting playback.", "error")
            return False
        self.stop_midi()
        self._midi_worker = MidiPlaybackWorker(self._destination, self._playback_finished)
        self._midi_worker.start()
        self._status("Playing…", "info")
        return True

    def stop_midi(self):
        if self._midi_worker is not None and self._midi_worker.is_alive():
            self._midi_worker.stop()

    def _playback_finished(self, message: str):
        self._emit("backend:playbackFinished", {"message": message})
        self._status(message, "info")
        self._midi_worker = None

    def _shutdown(self):
        self.stop_midi()
        self._stop_conversion.set()
        if self._midi_worker is not None and self._midi_worker.is_alive():
            self._midi_worker.join(timeout=1)
        if self._conversion_worker is not None and self._conversion_worker.is_alive():
            self._conversion_worker.join(timeout=3)
        with self._lock:
            if self._capture is not None:
                self._capture.release()
                self._capture = None
