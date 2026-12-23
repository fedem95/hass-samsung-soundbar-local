"""Night mode and voice amplifier for Samsung Soundbar Local."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SoundbarConfigEntry
from .entity import SoundbarSettingEntity
from .settings import SWITCHES


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SoundbarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switches, when the owner key is set."""
    if entry.runtime_data.ocf is not None:
        async_add_entities(
            SoundbarSwitch(entry.runtime_data, setting) for setting in SWITCHES
        )


class SoundbarSwitch(SoundbarSettingEntity, SwitchEntity):
    """An on/off sound setting."""

    @property
    def is_on(self) -> bool | None:
        value = self.setting_value
        return None if value is None else value == 1

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.async_set_setting(1)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_set_setting(0)
