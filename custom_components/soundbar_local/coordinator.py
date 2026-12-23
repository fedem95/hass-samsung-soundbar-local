"""Polling coordinator for Samsung Soundbar Local."""

from __future__ import annotations

import logging
import time
from dataclasses import replace

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import Soundbar, SoundbarError, SoundbarState
from .artwork import find_cover
from .const import CONF_COVER_LOOKUP, DOMAIN, SCAN_INTERVAL, SOURCES
from .tracks import Track, TrackAuthError, TrackError, TrackPortError, TrackReader

_LOGGER = logging.getLogger(__name__)

# Pause after a failed port search or a refused session, doubled each time.
_FIRST_PAUSE = 300
_MAX_PAUSE = 2400

type SoundbarConfigEntry = ConfigEntry[SoundbarCoordinator]


def track_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, int]]:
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
        tracks: TrackReader | None = None,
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
        self._tracks = tracks
        self._store = track_store(hass, entry.entry_id)
        self._searching = False
        self._pause = _FIRST_PAUSE
        self._paused_until = 0.0
        # Last track looked up, with its cover if one was found.
        self._looked_up: tuple[Track, Track] | None = None

    async def _async_setup(self) -> None:
        if self._tracks and (stored := await self._store.async_load()):
            self._tracks.port = stored.get("port")

    async def _async_update_data(self) -> SoundbarState:
        try:
            state = await self.soundbar.state()
        except SoundbarError as err:
            raise UpdateFailed(str(err)) from err
        if self._tracks is None:
            return state
        return replace(state, track=await self._async_track(self._tracks, state))

    async def _async_track(
        self, tracks: TrackReader, state: SoundbarState
    ) -> Track | None:
        """Read the track while something streams over Wi-Fi. Never fails."""
        source = state.source or ""
        # WIFI_AIRPLAY and the like; WIFI_IDLE is the selectable, silent input.
        if not state.power or not source.startswith("WIFI_") or source in SOURCES:
            await self.hass.async_add_executor_job(tracks.disconnect)
            return None
        if self._searching or time.monotonic() < self._paused_until:
            return None
        try:
            track = await self.hass.async_add_executor_job(tracks.read)
        except TrackPortError as err:
            _LOGGER.debug("Looking for the track port: %s", err)
            self._searching = True
            self.config_entry.async_create_background_task(
                self.hass, self._async_search(tracks), f"{self.name} track port"
            )
            return None
        except TrackAuthError:
            _LOGGER.warning(
                "The soundbar refused the track session; check the owner "
                "identity and key in the integration options"
            )
            self._back_off()
            return None
        except TrackError as err:
            _LOGGER.debug("Track not read: %s", err)
            return None
        self._pause = _FIRST_PAUSE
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

    async def _async_search(self, tracks: TrackReader) -> None:
        try:
            port = await self.hass.async_add_executor_job(tracks.search)
        finally:
            self._searching = False
        if port is None:
            _LOGGER.debug("Track port not found, next try in %s s", self._pause)
            self._back_off()
            return
        _LOGGER.debug("Track port found: %s", port)
        await self._store.async_save({"port": port})
        await self.async_request_refresh()

    def _back_off(self) -> None:
        self._paused_until = time.monotonic() + self._pause
        self._pause = min(self._pause * 2, _MAX_PAUSE)
