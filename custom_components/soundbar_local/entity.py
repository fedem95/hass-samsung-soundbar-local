"""Base entity for Samsung Soundbar Local."""

from __future__ import annotations

from homeassistant.const import EntityCategory
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import SoundbarCoordinator
from .settings import Setting


class SoundbarEntity(CoordinatorEntity[SoundbarCoordinator]):
    """Common device info for every entity of one soundbar."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SoundbarCoordinator, key: str | None) -> None:
        super().__init__(coordinator)
        host = coordinator.soundbar.host
        # The first release used the bare host as the media player unique id:
        # keep it so existing entities survive the update.
        self._attr_unique_id = host if key is None else f"{host}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, host)},
            manufacturer="Samsung",
            model=coordinator.model,
            name=f"Samsung {coordinator.model or 'Soundbar'}",
        )


class SoundbarSettingEntity(SoundbarEntity):
    """A sound setting on the OCF channel, unavailable when it does not apply."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: SoundbarCoordinator, setting: Setting) -> None:
        super().__init__(coordinator, setting.key)
        self._attr_translation_key = setting.key
        self._setting = setting

    @property
    def setting_value(self) -> int | None:
        return self.coordinator.data.settings.get(self._setting.key)

    @property
    def available(self) -> bool:
        return super().available and self.setting_value is not None

    async def async_set_setting(self, value: int) -> None:
        await self._async_write(self._setting, value)

    async def _async_write(self, setting: Setting, value: int) -> None:
        await self.coordinator.async_write(
            setting.path,
            setting.body(value),
            settings={**self.coordinator.data.settings, setting.key: value},
        )
