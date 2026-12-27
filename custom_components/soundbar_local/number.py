"""Volume and speaker levels for Samsung Soundbar Local."""

from __future__ import annotations

from dataclasses import replace

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import SoundbarError
from .coordinator import SoundbarConfigEntry, SoundbarCoordinator
from .entity import SoundbarEntity, SoundbarSettingEntity
from .settings import BASS, LEVELS, WOOFER_LEVEL, Setting

# One action at a time: SoundbarLevel restores the subwoofer after the bass, and
# a second action in between would take the bar's copy for the level to keep.
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SoundbarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the volume and, when the owner key is set, the levels."""
    coordinator = entry.runtime_data
    async_add_entities([SoundbarVolume(coordinator)])
    if coordinator.ocf is not None:
        async_add_entities(SoundbarLevel(coordinator, setting) for setting in LEVELS)


class SoundbarVolume(SoundbarEntity, NumberEntity):
    """The bar volume, readable and settable in standby too.

    Home Assistant hides a media player's volume while it is off, but the bar
    keeps reporting and accepting it in standby.
    """

    _attr_translation_key = "volume"
    _attr_native_min_value = 0
    _attr_native_max_value = 100
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: SoundbarCoordinator) -> None:
        super().__init__(coordinator, "volume")

    @property
    def native_value(self) -> int:
        return self.coordinator.data.volume

    async def async_set_native_value(self, value: float) -> None:
        level = round(value)
        try:
            await self.coordinator.soundbar.set_volume(level)
        except SoundbarError as err:
            raise HomeAssistantError(f"Soundbar command failed: {err}") from err
        self.coordinator.async_set_updated_data(
            replace(self.coordinator.data, volume=level)
        )
        await self.coordinator.async_request_refresh()


class SoundbarLevel(SoundbarSettingEntity, NumberEntity):
    """The level of a speaker or tone."""

    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: SoundbarCoordinator, setting: Setting) -> None:
        super().__init__(coordinator, setting)
        self._attr_native_min_value = setting.minimum
        self._attr_native_max_value = setting.maximum

    @property
    def native_value(self) -> int | None:
        return self.setting_value

    async def async_set_native_value(self, value: float) -> None:
        woofer = self.coordinator.data.settings.get(WOOFER_LEVEL.key)
        await self.async_set_setting(round(value))
        if self._setting is BASS and woofer is not None:
            # A HW-Q990D copies the new bass level to the subwoofer.
            await self._async_write(WOOFER_LEVEL, woofer)
