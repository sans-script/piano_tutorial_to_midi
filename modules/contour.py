"""Lightweight keyboard-key contour data shared by video analysis and conversion."""

from dataclasses import dataclass

import numpy as np


@dataclass
class Contour:
    contour: np.ndarray
    key_type: str = "W"
