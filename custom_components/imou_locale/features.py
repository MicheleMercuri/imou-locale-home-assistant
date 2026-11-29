"""Typed controls for the camera's local configuration tables (channel zero)."""

from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal


Kind = Literal["switch", "binary_sensor", "number", "select"]
Value = bool | int | str


@dataclass(frozen=True, slots=True)
class Feature:
    key: str
    table: str
    kind: Kind
    path: tuple[str | int, ...]
    minimum: int | None = None
    maximum: int | None = None
    choices: tuple[tuple[str, str | int], ...] = ()

    @property
    def options(self) -> tuple[str, ...]:
        return tuple(option for option, _ in self.choices)

    def _target(self, table: Any) -> tuple[dict | list, str | int]:
        # A few single-channel firmware versions return the channel object directly.
        if isinstance(table, list) and len(table) == 1:
            channel = table[0]
        elif isinstance(table, dict):
            channel = table
        else:
            raise ValueError("Expected a single-channel configuration")

        if not self.path:  # AudioInputVolume and AudioOutputVolume are scalar arrays.
            if not isinstance(table, list):
                raise ValueError("Expected a single-channel volume array")
            return table, 0

        node = channel
        for part in self.path[:-1]:
            node = node[part]
        key = self.path[-1]
        if not ((isinstance(node, dict) and isinstance(key, str))
                or (isinstance(node, list) and isinstance(key, int))):
            raise ValueError("Unexpected configuration shape")
        return node, key

    def read(self, table: Any) -> Value | None:
        """Return an HA value only if the camera supplies a recognized field."""
        try:
            parent, key = self._target(table)
            value = parent[key]
        except (ValueError, KeyError, IndexError, TypeError):
            return None
        if self.kind in ("switch", "binary_sensor"):
            return value if type(value) is bool else None
        if self.kind == "number":
            if type(value) is int and self.minimum <= value <= self.maximum:
                return value
            return None
        for option, wire_value in self.choices:
            if type(value) is type(wire_value) and value == wire_value:
                return option
        return None

    def updated(self, table: Any, value: Value | float) -> Any:
        """Return the entire original table with only this existing field changed."""
        if self.kind == "binary_sensor":
            raise ValueError("Read-only setting")
        if self.read(table) is None:
            raise ValueError("Setting unavailable on this camera")
        if self.kind == "switch":
            if type(value) is not bool:
                raise ValueError("Expected a boolean")
        elif self.kind == "number":
            if type(value) is float and value.is_integer():
                value = int(value)
            if type(value) is not int or not self.minimum <= value <= self.maximum:
                raise ValueError("Number outside the supported range")
        else:
            if type(value) is not str or value not in self.options:
                raise ValueError("Unknown setting option")
            value = dict(self.choices)[value]
        result = deepcopy(table)
        parent, key = self._target(result)
        parent[key] = value
        return result


# Dahua's table names, field casing and select values are significant.
_FEATURES = [
    Feature("motion_detection", "MotionDetect", "switch", ("Enable",)),
    Feature("motion_recording", "MotionDetect", "switch", ("EventHandler", "RecordEnable")),
    Feature("motion_snapshot", "MotionDetect", "switch", ("EventHandler", "SnapshotEnable")),
    Feature("smart_motion", "SmartMotionDetect", "switch", ("Enable",)),
    Feature("human_detection", "SmartMotionDetect", "switch", ("ObjectTypes", "Human")),
    Feature("vehicle_detection", "SmartMotionDetect", "switch", ("ObjectTypes", "Vehicle")),
    Feature("smart_sensitivity", "SmartMotionDetect", "select", ("Sensitivity",),
            choices=(("low", "Low"), ("middle", "Middle"), ("high", "High"))),
    Feature("audio_detection", "AudioDetect", "switch", ("Enable",)),
    Feature("audio_anomaly_detection", "AudioDetect", "switch", ("AnomalyDetect",)),
    Feature("audio_sensitivity", "AudioDetect", "number", ("AnomalySensitive",), 1, 100),
    Feature("privacy_mode", "LeLensMask", "switch", ("Enable",)),
    Feature("image_mirror", "VideoImageControl", "switch", ("Mirror",)),
    Feature("image_flip", "VideoImageControl", "switch", ("Flip",)),
    Feature("osd_timestamp", "VideoWidget", "switch", ("TimeTitle", "EncodeBlend")),
    Feature("osd_weekday", "VideoWidget", "switch", ("TimeTitle", "ShowWeek")),
    Feature("osd_channel_title", "VideoWidget", "switch", ("ChannelTitle", "EncodeBlend")),
    Feature("microphone_volume", "AudioInputVolume", "number", (), 0, 100),
    Feature("speaker_volume", "AudioOutputVolume", "number", (), 0, 100),
    Feature("audio_denoise", "AudioInDenoise", "switch", ("enable",)),
    Feature("main_stream_audio", "Encode", "switch", ("MainFormat", 0, "AudioEnable")),
    Feature("sub_stream_audio", "Encode", "switch", ("ExtraFormat", 0, "AudioEnable")),
    Feature("record_mode", "RecordMode", "select", ("Mode",),
            choices=(("auto", 0), ("manual", 1), ("stop", 2))),
    Feature("status_led", "LightGlobal", "binary_sensor", ("Enable",)),
]

# The first three scene indexes are day, night and normal. They can have
# different settings. A control updates only its named profile.
for index, profile in enumerate(("day", "night", "normal")):
    _FEATURES.extend((
        Feature(f"illuminator_{profile}", "Lighting", "select", (index, "Mode"),
                choices=(("auto", "Auto"), ("manual", "Manual"), ("off", "Off"))),
        Feature(f"day_night_{profile}", "VideoInDayNight", "select", (index, "Mode"),
                choices=(("auto", "Brightness"), ("color", "Color"), ("black_white", "BlackWhite"))),
    ))

for index in range(3):
    for field in ("Brightness", "Contrast", "Saturation", "Hue"):
        _FEATURES.append(Feature(
            f"image_{field.lower()}_{index + 1}", "VideoColor", "number",
            (index, field), 0, 100,
        ))

for index in range(4):
    for name, field in (("sensitivity", "Sensitive"), ("threshold", "Threshold")):
        _FEATURES.append(Feature(
            f"motion_region_{index + 1}_{name}", "MotionDetect", "number",
            ("MotionDetectWindow", index, field), 0, 100,
        ))

FEATURES = {feature.key: feature for feature in _FEATURES}


def _region_window(table: Any, region: int) -> dict:
    """Locate a supported V3 region and validate its original 22 × 18 mask."""
    if type(region) is not int or not 1 <= region <= 4:
        raise ValueError("Region must be 1 through 4")
    channel = table[0] if isinstance(table, list) and len(table) == 1 else table
    if not isinstance(channel, dict) or channel.get("DetectVersion") != "V3.0":
        raise ValueError("Expected MotionDetect V3.0")
    windows = channel.get("MotionDetectWindow")
    if not isinstance(windows, list) or len(windows) < region:
        raise ValueError("Region not available")
    window = windows[region - 1]
    if not isinstance(window, dict):
        raise ValueError("Invalid region")
    masks = window.get("Region")
    if not isinstance(masks, list) or len(masks) != 18 or any(
        type(mask) is not int or not 0 <= mask < (1 << 22) for mask in masks
    ):
        raise ValueError("Unsupported camera grid")
    return window


def read_motion_region(table: Any, region: int) -> list[str]:
    """Return 18 rows, top to bottom, with the leftmost cell first in each row."""
    # The device encodes the leftmost cell in the least significant bit.
    return [format(mask, "022b")[::-1] for mask in _region_window(table, region)["Region"]]


def updated_motion_region(table: Any, region: int, rows: list[str]) -> Any:
    """Copy the table, replacing only the selected window's region bitmasks."""
    if not isinstance(rows, list) or len(rows) != 18 or any(
        not isinstance(row, str) or len(row) != 22 or set(row) - {"0", "1"} for row in rows
    ):
        raise ValueError("Expected 18 strings of 22 binary digits")
    copy = deepcopy(table)
    window = _region_window(copy, region)
    window["Region"] = [int(row[::-1], 2) for row in rows]
    return copy
