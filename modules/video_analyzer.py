"""Detect the visible piano keys in a user-selected video-frame rectangle."""

import logging

import cv2
import numpy as np

from modules.contour import Contour
from modules.note_tools import find_start_note


logger = logging.getLogger(__name__)


class VideoAnalyzer:
    def __init__(self, width: int | None = None, height: int | None = None):
        self.frame: np.ndarray | None = None
        self.width = width
        self.height = height
        self.start_note = None

    def get_frame(self) -> np.ndarray | None:
        return self.frame

    def set_frame(self, frame: np.ndarray) -> None:
        self.frame = frame

    def detect_contours(self, origin: tuple[int, int], end_point: tuple[int, int]):
        """Return detected keys, an inferred starting pitch, and user-facing feedback."""
        if self.frame is None:
            return [], None, ("No video frame is available yet. Wait for the preview, then select again.", False)

        x_start, x_end = sorted((int(origin[0]), int(end_point[0])))
        y_start, y_end = sorted((int(origin[1]), int(end_point[1])))
        x_start = max(0, min(self.frame.shape[1], x_start))
        x_end = max(0, min(self.frame.shape[1], x_end))
        y_start = max(0, min(self.frame.shape[0], y_start))
        y_end = max(0, min(self.frame.shape[0], y_end))
        frame_cropped = self.frame[y_start:y_end, x_start:x_end]
        if frame_cropped.size == 0:
            return [], None, ("The selection is empty. Drag across the keyboard area and try again.", False)

        contours = self._find_keys(frame_cropped, x_start, y_start)
        contours.sort(key=lambda item: cv2.boundingRect(item[1])[0])
        contour_objects = [Contour(contour=contour, key_type=kind) for kind, contour in contours]

        if not contours:
            return [], None, (
                "No keys found. Drag from just above the black keys all the way down to the bottom edge "
                "of the white keys, on a frame where the keyboard is visible.",
                False,
            )

        white_count = sum(kind == "W" for kind, _ in contours)
        black_count = sum(kind == "B" for kind, _ in contours)
        try:
            self.start_note = find_start_note([kind for kind, _ in contours])
        except Exception as error:
            logger.info("Couldn't infer the first note from the detected key pattern: %s", error)
            self.start_note = None

        summary = f"{len(contours)} keys ({white_count} white, {black_count} black)."
        if self.start_note is None:
            summary += " Pick the first key below."
        return contour_objects, self.start_note, (summary, True)

    @staticmethod
    def _find_keys(crop: np.ndarray, x0: int, y0: int) -> list[tuple[str, np.ndarray]]:
        """Locate keys in a crop: unpressed keys are bright and unsaturated ("ivory").

        White keys sit on a regular grid, so the grid is fitted to the thin separator
        lines; pressed (colored) keys and a sloppy selection above the keyboard still work.
        """
        def spans(mask):
            edges = np.diff(np.pad(mask.astype(np.int8), (1, 1)))
            return list(zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)))

        def rect(kind, left, top, right, bottom):
            pts = [[[x0 + left, y0 + top]], [[x0 + right, y0 + top]],
                   [[x0 + right, y0 + bottom]], [[x0 + left, y0 + bottom]]]
            return kind, np.array(pts, dtype=np.int32)

        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        ivory = (hsv[..., 2] > 150) & (hsv[..., 1] < 90)
        height, width = ivory.shape
        coverage = ivory.mean(axis=1)
        rows = np.flatnonzero(coverage > 0.3)
        if rows.size == 0 or width < 24:
            return []
        top = int(rows[0])
        white_rows = np.flatnonzero(coverage[top:] > 0.75) + top
        if white_rows.size == 0:
            return []
        black_bottom = int(white_rows[0])
        bottom = height - 1
        if bottom - black_bottom < 3:  # selection stops inside the black-key zone
            black_bottom = top + int((bottom - top) * 0.62)
        white_y = (black_bottom + bottom) // 2
        black_y = (top + black_bottom) // 2

        # Thin non-ivory gaps along the white row are key separators.
        max_gap = max(3, width // 100)
        separators = np.array([(a + b - 1) / 2 for a, b in spans(~ivory[white_y]) if b - a <= max_gap])
        if separators.size < 3:
            return []
        gaps = np.diff(separators)
        pitch = float(np.median(gaps[gaps > max_gap]))
        index = np.round((separators - separators[0]) / pitch)
        pitch, offset = np.polyfit(index, separators, 1)
        if pitch < 4:
            return []
        first = offset - np.ceil(offset / pitch) * pitch
        lines = np.arange(first, width + pitch, pitch)

        keys = []
        for left, right in zip(lines[:-1], lines[1:]):
            a, b = max(0.0, left), min(width - 1.0, right)
            if b - a >= pitch * 0.5:
                keys.append(rect("W", int(round(a)), black_bottom + 1, int(round(b)), bottom))

        black_mask = ~ivory[black_y]
        dark = hsv[black_y, :, 2] < 90
        black_spans = spans(black_mask)
        found: dict[int, tuple[int, int]] = {}
        for i, x in enumerate(lines):
            if not pitch * 0.3 <= x <= width - 1 - pitch * 0.3:
                continue
            xi = int(round(x))
            span = next(((a, b) for a, b in black_spans if a <= xi < b), None)
            if span is None:
                continue
            a, b = span
            if b - a < pitch * 0.3:  # just the separator between two white keys
                continue
            if b - a > pitch * 0.9:  # merged with a pressed (colored) white key
                near = dark[max(0, xi - int(pitch * 0.15)):xi + int(pitch * 0.15) + 1]
                if near.mean() < 0.5:
                    continue
                a, b = xi - int(pitch * 0.3), xi + int(pitch * 0.3)
            found[i] = (int(a), int(b))

        # Black keys repeat 2-3 per octave (C|D, D|E, F|G, G|A, A|B). Take the phase that
        # best matches what was seen, then fill keys hidden by highlights and drop strays.
        octave = (1, 1, 0, 1, 1, 1, 0)
        phase = max(range(7), key=lambda p: sum(
            (i in found) == bool(octave[(i + p) % 7]) for i in range(len(lines))))
        half = int(np.median([b - a for a, b in found.values()]) // 2) if found else int(pitch * 0.3)
        for i, x in enumerate(lines):
            if not octave[(i + phase) % 7] or not half <= x <= width - 1 - half:
                continue
            xi = int(round(x))
            a, b = found.get(i, (xi - half, xi + half))
            keys.append(rect("B", max(0, a), top, min(width - 1, b - 1), black_bottom))
        keys.sort(key=lambda item: cv2.boundingRect(item[1])[0])
        return keys
