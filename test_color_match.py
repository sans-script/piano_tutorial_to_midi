"""Run: .venv\\Scripts\\python.exe test_color_match.py"""
import cv2
import numpy as np

from modules.midi_converter import MidiConverter
from modules.video_config import VideoConfig


def hls_of(rgb):
    pixel = np.uint8([[rgb[::-1]]])  # RGB -> BGR pixel
    return (*cv2.cvtColor(pixel, cv2.COLOR_BGR2HLS)[0, 0].astype(float), 0.0)


converter = object.__new__(MidiConverter)  # skip opening a video
converter.config = VideoConfig(video_file=None, key_contours=[], midi_start_note=0, key_colors={
    "left_black": (0x19, 0x71, 0xE8), "left_white": (0x74, 0xAC, 0xE4),
    "right_black": (0x3A, 0xBC, 0x00), "right_white": (0x82, 0xFF, 0x00),
})
assert converter.matches_reference_key_color(0, hls_of((0x1B, 0x73, 0xE5))) == (0, "left")
assert converter.matches_reference_key_color(1, hls_of((0x3C, 0xB8, 0x05))) == (1, "right")
assert converter.matches_reference_key_color(2, hls_of((0xF0, 0xEE, 0xE0))) is None  # unlit ivory key
print("ok")
