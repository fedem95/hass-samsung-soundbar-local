"""Polling coordinator for Samsung Soundbar Local."""

from __future__ import annotations

import logging
import time
from dataclasses import replace
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import Soundbar, SoundbarError, SoundbarState
from .artwork import find_cover
from .const import CONF_COVER_LOOKUP, DOMAIN, SCAN_INTERVAL, SOURCES
from .ocf import (
    OcfAuthError,
    OcfClient,
    OcfError,
    OcfPortError,
    Reading,
    Track,
)

_LOGGER = logging.getLogger(__name__)

# Pause after a failed port search or a refused session, doubled each time.
_FIRST_PAUSE = 300
_MAX_PAUSE = 2400

type SoundbarConfigEntry = ConfigEntry[SoundbarCoordinator]


def port_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, int]]:
    """Where the last DTLS port is kept across Home Assistant restarts."""
    return Store(hass, 1, f"{DOMAIN}.{entry_id}")


class SoundbarCoordinator(DataUpdateCoordinator[SoundbarState]):
    """Read the whole soundbar state every SCAN_INTERVAL."""

    config_entry: SoundbarConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: SoundbarConfigEntry,
        soundbar: Soundbar,
        model: str | None,
        ocf: OcfClient | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {soundbar.host}",
            update_interval=SCAN_INTERVAL,
        )
        self.soundbar = soundbar
        self.model = model
        self.ocf = ocf
        self._store = port_store(hass, entry.entry_id)
        self._searching = False
        self._pause = _FIRST_PAUSE
        self._paused_until = 0.0
        # Last track looked up, with its cover if one was found.
        self._looked_up: tuple[Track, Track] | None = None

    async def _async_setup(self) -> None:
        if self.ocf and (stored := await self._store.async_load()):
            self.ocf.port = stored.get("port")

    async def _async_update_data(self) -> SoundbarState:
        try:
            state = await self.soundbar.state()
        except SoundbarError as err:
            raise UpdateFailed(str(err)) from err
        if self.ocf is None:
            return state
        reading = await self._async_read(self.ocf, state)
        return replace(
            state,
            settings=reading.settings,
            playback=reading.playback,
            track=await self._async_cover(reading.track),
        )

    async def _async_read(self, ocf: OcfClient, state: SoundbarState) -> Reading:
        """Read the OCF channel while the bar is on. Never fails."""
        if not state.power:
            await self.hass.async_add_executor_job(ocf.disconnect)
            return Reading()
        if self._searching or time.monotonic() < self._paused_until:
            return Reading()
        source = state.source or ""
        # WIFI_AIRPLAY and the like; WIFI_IDLE is the selectable, silent input.
        streaming = source.startswith("WIFI_") and source not in SOURCES
        try:
            reading = await self.hass.async_add_executor_job(ocf.read, streaming)
        except OcfPortError as err:
            _LOGGER.debug("Looking for the OCF port: %s", err)
            self._searching = True
            self.config_entry.async_create_background_task(
                self.hass, self._async_search(ocf), f"{self.name} OCF port"
            )
            return Reading()
        except OcfAuthError:
            _LOGGER.warning(
                "The soundbar refused the OCF session; check the owner "
                "identity and key in the integration options"
            )
            self._back_off()
            return Reading()
        except OcfError as err:
            _LOGGER.debug("OCF channel not read: %s", err)
            return Reading()
        self._pause = _FIRST_PAUSE
        return reading

    async def async_write(
        self, path: str, body: dict[str, Any], *, resend: bool = True, **changes: Any
    ) -> None:
        """Send a command over the OCF channel and show the expected state.

        The next poll reads what the bar really did.
        """
        if self.ocf is None:
            raise HomeAssistantError("The owner identity and key are not set")
        try:
            await self.hass.async_add_executor_job(
                lambda: self.ocf.write(path, body, resend=resend)
            )
        except OcfError as err:
            raise HomeAssistantError(f"Soundbar command failed: {err}") from err
        self.async_set_updated_data(replace(self.data, **changes))

    async def _async_cover(self, track: Track | None) -> Track | None:
        if track is None or not self.config_entry.options.get(CONF_COVER_LOOKUP):
            return track
        if self._looked_up is None or self._looked_up[0] != track:
            cover = await find_cover(
                async_get_clientsession(self.hass),
                track,
                self.hass.config.country or "US",
            )
            self._looked_up = (track, replace(track, cover=cover))
        return self._looked_up[1]

    async def _async_search(self, ocf: OcfClient) -> None:
        try:
            port = await self.hass.async_add_executor_job(ocf.search)
        finally:
            self._searching = False
        if port is None:
            _LOGGER.debug("OCF port not found, next try in %s s", self._pause)
            self._back_off()
            return
        _LOGGER.debug("OCF port found: %s", port)
        await self._store.async_save({"port": port})
        await self.async_request_refresh()

    def _back_off(self) -> None:
        self._paused_until = time.monotonic() + self._pause
        self._pause = min(self._pause * 2, _MAX_PAUSE)
