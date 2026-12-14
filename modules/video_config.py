from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
import yaml
import numpy as np


@dataclass
class VideoConfig:
    key_contours: list[np.array]
    video_file: Path
    key_colors: dict[str, tuple[int, int, int]]
    midi_start_note: int

    def as_dict(self) -> dict:
        yaml_dict = {}
        yaml_dict["key_contours"] = [contour.tolist() for contour in self.key_contours]
        yaml_dict["video_file"] = str(self.video_file.absolute())
        yaml_dict["key_colors"] = {
            key: "#%02x%02x%02x" % tuple(int(channel) for channel in color[:3])
            for key, color in self.key_colors.items()
        }
        yaml_dict["midi_start_note"] = self.midi_start_note
        return yaml_dict

    @classmethod
    def from_yaml(cls, source_file: Path | str) -> VideoConfig:
        source_file = Path(source_file)
        with source_file.open() as f:
            yaml_dict = yaml.load(f, Loader=yaml.Loader)
        # conversion to correct datatype
        yaml_dict["key_contours"] = [np.array(contour) for contour in yaml_dict["key_contours"]]
        yaml_dict["video_file"] = Path(yaml_dict["video_file"])
        yaml_dict["key_colors"] = {key: cls._parse_color(color) for key, color in yaml_dict["key_colors"].items()}
        return cls(**yaml_dict)

    @staticmethod
    def _parse_color(value) -> tuple[int, int, int]:
        if isinstance(value, str) and value.startswith("#") and len(value) == 7:
            return tuple(int(value[index:index + 2], 16) for index in (1, 3, 5))
        if isinstance(value, int):
            return ((value >> 16) & 255, (value >> 8) & 255, value & 255)
        channels = list(value)
        if len(channels) >= 3:
            if len(channels) == 4 and channels[0] > 255:
                return ((channels[0] >> 16) & 255, (channels[0] >> 8) & 255, channels[0] & 255)
            return tuple(int(channel) for channel in channels[:3])
        raise ValueError(f"Unsupported key color value: {value!r}")

    def to_yaml(self, destination_file: Path | str):
        destination_file = Path(destination_file)
        with destination_file.open("w") as f:
            yaml.dump(self.as_dict(), f)
        pass
