from dataclasses import dataclass
import functools
import colorsys
from typing import Callable
from modules.video_config import VideoConfig
import cv2
import numpy as np
import mido


# Shared look for the live detection preview and the keyboard-selection result (BGR).
HAND_COLORS = {"left": (255, 0, 255), "right": (0, 255, 255)}
EDGE_KERNEL = np.ones((7, 7), dtype=np.uint8)
SEAM_KERNEL = np.ones((2, 2), dtype=np.uint8)


def build_display_masks(contours, shape) -> list[np.ndarray]:
    """Masks covering each full visible key face (white keys minus the black keys over them)."""
    masks = []
    for contour in contours:
        mask = np.zeros(shape[:2], np.uint8)
        cv2.drawContours(mask, [contour], -1, 255, -1)
        masks.append(mask)
    if not masks:
        return masks
    boxes = [cv2.boundingRect(contour) for contour in contours]
    keyboard_top = min(y for _, y, _, _ in boxes)
    keyboard_bottom = max(y + height for _, y, _, height in boxes) - 1
    black_union = functools.reduce(
        cv2.bitwise_or,
        [mask for mask, (_, y, _, _) in zip(masks, boxes) if y == keyboard_top],
        np.zeros(shape[:2], np.uint8),
    )
    visible_white_area = cv2.bitwise_not(black_union)
    display = []
    for mask, (x, y, width, _) in zip(masks, boxes):
        if y > keyboard_top:
            full_key = np.zeros(shape[:2], np.uint8)
            cv2.rectangle(full_key, (x, keyboard_top), (x + width - 1, keyboard_bottom), 255, -1)
            display.append(cv2.bitwise_and(full_key, visible_white_area))
        else:
            display.append(mask)
    return display


def dim_frame(frame: np.ndarray) -> np.ndarray:
    return cv2.convertScaleAbs(frame, alpha=0.42)


def paint_keys(frame: np.ndarray, masks: list[np.ndarray], color, outline_each: bool = False) -> None:
    """Tint the keys with `color` and draw a thick outline (around each key or their union)."""
    if not masks:
        return
    union = functools.reduce(cv2.bitwise_or, masks)
    tint = np.zeros_like(frame)
    tint[:] = color
    tinted_frame = cv2.addWeighted(frame, 0.18, tint, 0.82, 0)
    frame[union > 0] = tinted_frame[union > 0]
    for mask in masks if outline_each else [union]:
        frame[cv2.morphologyEx(mask, cv2.MORPH_GRADIENT, EDGE_KERNEL) > 0] = color
    if outline_each:  # thin dark seam so neighbouring keys of the same color stay apart
        for mask in masks:
            frame[cv2.morphologyEx(mask, cv2.MORPH_GRADIENT, SEAM_KERNEL) > 0] = (0, 0, 0)


def draw_badge(frame: np.ndarray, title: str, items: list[tuple[str, tuple[int, int, int]]]) -> None:
    font, scale = cv2.FONT_HERSHEY_SIMPLEX, 0.55
    x = 14 + cv2.getTextSize(title, font, scale, 1)[0][0] + 14
    widths = [cv2.getTextSize(text, font, scale, 2)[0][0] for text, _ in items]
    cv2.rectangle(frame, (8, 8), (x + sum(widths) + 14 * len(items), 38), (0, 0, 0), -1)
    cv2.putText(frame, title, (14, 29), font, scale, (255, 255, 255), 1)
    for (text, color), width in zip(items, widths):
        cv2.putText(frame, text, (x, 29), font, scale, color, 2)
        x += width + 14


@dataclass
class MidiConverter:
    TRACKS = ["left", "right"]
    SOURCE_BPM = 75
    # Maximum deviations for HSL color matching
    H_DEV = 10 # Hue
    S_DEV = 60 # Saturation
    L_DEV = 60 # Lightness

    config: VideoConfig
    generate_masks: bool = False
    time_signature: tuple[int, int] = (4, 4)
    start_frame: int = 0
    end_frame: int | None = None  # exclusive; None = until the end of the video

    def __post_init__(self):
        self.cap = cv2.VideoCapture(str(self.config.video_file))
        if not self.cap.isOpened():
            raise ValueError(f"Could not open video: {self.config.video_file}")
        self.tracks = {track: mido.MidiTrack() for track in self.TRACKS}
        # MIDI time starts at the first converted frame, not at the start of the video.
        self.frames_since_last_midi_message = {track: self.start_frame for track in self.TRACKS}
        self.note_on_counts = {track: 0 for track in self.TRACKS}
        self.mid = mido.MidiFile()
        conductor_track = mido.MidiTrack()
        self.mid.tracks.extend([conductor_track, self.tracks["right"], self.tracks["left"]])
        self.tempo = mido.bpm2tempo(self.SOURCE_BPM)
        conductor_track.extend(
            [
                mido.MetaMessage("set_tempo", tempo=self.tempo, time=0),
                mido.MetaMessage(
                    "time_signature",
                    numerator=self.time_signature[0],
                    denominator=self.time_signature[1],
                    time=0,
                ),
            ]
        )
        self.tracks["right"].insert(0, mido.MetaMessage("track_name", name="Right hand", time=0))
        self.tracks["left"].insert(0, mido.MetaMessage("track_name", name="Left hand", time=0))

        # Generate masks
        ret, frame = self.cap.read()
        if not ret or frame is None:
            raise ValueError("The video contains no readable frames.")
        # Sample only the middle of each key: edges, separators and glow from the
        # neighbours would drag the mean hue away from the key's real color.
        self.masks = {}
        for key_num, contour in enumerate(self.config.key_contours):
            x, y, width, height = cv2.boundingRect(contour)
            mask = np.zeros(frame.shape[:2], np.uint8)
            cv2.rectangle(mask, (x + width // 4, y + height // 5),
                          (x + width - 1 - width // 4, y + height - 1 - height // 5), 255, -1)
            self.masks[key_num] = mask

        # Keep compact sampling masks for color detection, but build separate
        # display masks that cover each full visible key face.
        self.display_masks = dict(enumerate(build_display_masks(self.config.key_contours, frame.shape)))

        self.pressed_key_state = set()
        self.cap.set(cv2.CAP_PROP_POS_FRAMES, self.start_frame)

    def matches_reference_key_color(
        self, piano_key_num: int, piano_key_color: tuple[int, int, int, int]
    ) -> tuple[int, str] | None:
        hue, lightness, saturation, _ = piano_key_color
        best_match = None
        best_score = float("inf")
        for piano_key_type, piano_key_reference_color in self.config.key_colors.items():
            red, green, blue = piano_key_reference_color[:3]
            normalized_hue, normalized_lightness, normalized_saturation = colorsys.rgb_to_hls(
                red / 255, green / 255, blue / 255
            )
            ref_hue = normalized_hue * 180
            ref_saturation = normalized_saturation * 255
            ref_lightness = normalized_lightness * 255
            if ref_hue < 0:
                continue
            hue_delta = abs(hue - ref_hue)  # both on OpenCV's 0-180 scale
            hue_delta = min(hue_delta, 180 - hue_delta)
            lightness_delta = abs(lightness - ref_lightness)
            saturation_delta = abs(saturation - ref_saturation)
            if hue_delta > self.H_DEV or lightness_delta > self.L_DEV or saturation_delta > self.S_DEV:
                continue

            score = (
                (hue_delta / self.H_DEV) ** 2
                + (lightness_delta / self.L_DEV) ** 2
                + (saturation_delta / self.S_DEV) ** 2
            )
            if score < best_score:
                hand = "left" if "left" in piano_key_type else "right"
                best_match = (piano_key_num, hand)
                best_score = score
        return best_match

    def update_state(self, pressed_keys, frame_num):
        time_delta = {}
        note_on = pressed_keys.difference(self.pressed_key_state)
        note_off = self.pressed_key_state.difference(pressed_keys)
        self.pressed_key_state = pressed_keys
        # Update delta time
        for hand in self.TRACKS:
            if hand in [v for k,v in note_on|note_off]:
                elapsed_ms = 1000 * (frame_num - self.frames_since_last_midi_message[hand]) / self.cap.get(cv2.CAP_PROP_FPS)
                time_delta[hand] = round(
                    elapsed_ms * self.mid.ticks_per_beat * 1000 / self.tempo
                )
                self.frames_since_last_midi_message[hand] = frame_num
                

        for (key, hand )in note_on:
            self.tracks[hand].append(mido.Message('note_on', note=self.config.midi_start_note + key, velocity=60, time=time_delta[hand]))
            self.note_on_counts[hand] += 1
            time_delta[hand] = 0
        for (key, hand )in note_off:
            self.tracks[hand].append(mido.Message('note_off', note=self.config.midi_start_note + key, velocity=60, time=time_delta[hand]))
            time_delta[hand] = 0
        pass

    @property
    def total_notes_detected(self):
        return sum(self.note_on_counts.values())

    def finish(self):
        """Close notes that remain held when the final video frame is reached."""
        if self.pressed_key_state:
            self.update_state(set(), self.frames_total)

    @property
    def is_completed(self):
        return self.frame_num >= self.frames_total

    @property
    def frame_num(self):
        return self.cap.get(cv2.CAP_PROP_POS_FRAMES)

    @property
    def frames_total(self):
        count = self.cap.get(cv2.CAP_PROP_FRAME_COUNT)
        return count if self.end_frame is None else min(count, self.end_frame)

    def save(self, name):
        self.mid.save(name)

    def process_frame(self):
        frame_num = self.cap.get(cv2.CAP_PROP_POS_FRAMES)
        ret, frame = self.cap.read()
        if not ret or frame is None:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, self.frames_total)
            return None
        # Convert the image to HLS
        frame_hls = cv2.cvtColor(frame, cv2.COLOR_BGR2HLS)
        # Calculate the mean color of every key
        means = {piano_key : cv2.mean(frame_hls, mask=self.masks[piano_key]) for piano_key in range(len(self.config.key_contours))}
        # Obtain which keys are pressed by which hand
        pressed_keys = set()
        for key, mean in means.items():
            match = self.matches_reference_key_color(key, mean)
            if match is not None:
                pressed_keys.add(match)

        # Update the state and transmit the midi events
        self.update_state(pressed_keys, frame_num)
        
        # and all the masks of the found keys
        if self.generate_masks:
            frame = dim_frame(frame)
            counts = {}
            for hand, color in HAND_COLORS.items():
                hand_keys = [key for key, detected_hand in pressed_keys if detected_hand == hand]
                counts[hand] = len(hand_keys)
                paint_keys(frame, [self.display_masks.get(key, self.masks[key]) for key in hand_keys], color)
            draw_badge(frame, "DETECTED", [
                (f"LEFT: {counts['left']}", HAND_COLORS["left"]),
                (f"RIGHT: {counts['right']}", HAND_COLORS["right"]),
            ])
        return frame


def note_onsets(mid: mido.MidiFile) -> list[float]:
    """Start time in seconds of every note in the file."""
    onsets, now = [], 0.0
    for message in mid:  # merged tracks, .time already in seconds
        now += message.time
        if message.type == "note_on" and message.velocity > 0:
            onsets.append(now)
    return onsets


def estimate_bpm(onsets: list[float], low: int = 50, high: int = 140) -> int | None:
    """Beat tempo from note onsets: autocorrelation of the onset train, with a
    mild preference for tempos near 100 BPM. Half/double tempo is inherently
    ambiguous (ponytail: capped at 140 so fast pulses read as half-time; the user can override)."""
    if len(onsets) < 8:
        return None
    step = 0.01
    train = np.zeros(int(max(onsets) / step) + 2)
    np.add.at(train, (np.asarray(onsets) / step).astype(int), 1.0)
    train = np.convolve(train, np.exp(-0.5 * (np.arange(-5, 6) / 2.0) ** 2), mode="same")
    best_bpm, best_score = None, -1.0
    for bpm in range(low, high + 1):
        lag = 60 / bpm / step
        lag_lo = int(lag)
        frac = lag - lag_lo
        if lag_lo + 1 >= len(train):
            continue
        a = np.dot(train[:-lag_lo], train[lag_lo:])
        b = np.dot(train[:-(lag_lo + 1)], train[lag_lo + 1:])
        score = ((1 - frac) * a + frac * b) * np.exp(-0.5 * (np.log2(bpm / 100) / 0.9) ** 2)
        if score > best_score:
            best_bpm, best_score = bpm, score
    return best_bpm


def set_bpm(mid: mido.MidiFile, bpm: float) -> None:
    """Change the tempo without changing when notes sound: ticks are rescaled."""
    new_tempo = mido.bpm2tempo(bpm)
    old_tempo = next((m.tempo for m in mid.tracks[0] if m.type == "set_tempo"), 500_000)
    factor = old_tempo / new_tempo
    for track in mid.tracks:
        absolute = rounded = 0
        for message in track:
            absolute += message.time
            target = round(absolute * factor)
            message.time, rounded = target - rounded, target
            if message.type == "set_tempo":
                message.tempo = new_tempo
