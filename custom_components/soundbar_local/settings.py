"""Sound settings of the bar that only its local OCF channel exposes.

Fields, ranges and bodies as LocalThings writes them; read on a HW-Q990D.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

_PREFIX = "x.com.samsung.networkaudio."
_CHANNELS = f"{_PREFIX}channelVolume"

ADVANCED = "/sec/networkaudio/advancedaudio"
CHANNELS = "/sec/networkaudio/channelVolume"
TONE = "/sec/networkaudio/tone"
WOOFER = "/sec/networkaudio/woofer"
SETTINGS_PATHS = (ADVANCED, CHANNELS, TONE, WOOFER)


@dataclass(frozen=True, slots=True)
class Setting:
    """One whole-number setting. A switch goes from 0 to 1."""

    key: str
    path: str
    field: str
    minimum: int = -6
    maximum: int = 6

    def read(self, data: dict[str, Any]) -> int | None:
        """Value in the answer of ``path``; None when it does not apply now."""
        if self.path == CHANNELS:
            for row in data.get(_CHANNELS) or []:
                # Status 0 is a speaker that is off or detached, -1 unsupported.
                if row.get("name") == self.field and row.get("status", 1) == 1:
                    return self._valid(row.get("value"))
            return None
        if self.path == WOOFER and data.get(f"{_PREFIX}connection") != "on":
            return None
        return self._valid(data.get(_PREFIX + self.field))

    def _valid(self, value: Any) -> int | None:
        if type(value) is int and self.minimum <= value <= self.maximum:
            return value
        return None

    def body(self, value: int) -> dict[str, Any]:
        """What to write to ``path`` to set the value."""
        if self.path == CHANNELS:
            return {_CHANNELS: [{"name": self.field, "value": value}]}
        return {_PREFIX + self.field: value}


SWITCHES = (
    Setting("night_mode", ADVANCED, "nightmode", 0, 1),
    Setting("voice_amplifier", ADVANCED, "voiceamplifier", 0, 1),
)
WOOFER_LEVEL = Setting("woofer_level", WOOFER, "woofer", -12, 6)
BASS = Setting("bass", TONE, "bass")
LEVELS = (
    WOOFER_LEVEL,
    BASS,
    Setting("treble", TONE, "treble"),
    Setting("center_level", CHANNELS, "Spk_Center"),
    Setting("side_level", CHANNELS, "Spk_Side"),
    Setting("wide_level", CHANNELS, "Spk_Wide"),
    Setting("front_top_level", CHANNELS, "Spk_Front_Top"),
    Setting("rear_level", CHANNELS, "Spk_Rear"),
    Setting("rear_top_level", CHANNELS, "Spk_Rear_Top"),
    Setting("rear_side_level", CHANNELS, "Spk_Rear_Side"),
)


def read_settings(answers: dict[str, dict[str, Any]]) -> dict[str, int]:
    """Answers by path -> value by setting key, only for those that apply."""
    values = {
        setting.key: setting.read(answers.get(setting.path) or {})
        for setting in SWITCHES + LEVELS
    }
    return {key: value for key, value in values.items() if value is not None}
