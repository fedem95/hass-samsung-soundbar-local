"""Media player entity for Samsung Soundbar Local."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import SoundbarError
from .const import (
    CONF_SOURCES,
    NAME_OPTIONS,
    REPORTED_SOURCES,
    SOUND_MODES,
    SOUND_MODES_BY_MODEL,
    SOURCES,
)
from .coordinator import SoundbarConfigEntry, SoundbarCoordinator
from .entity import SoundbarEntity

_PLAYBACK_PATH = "/sec/networkaudio/av/mediaPlayback"
_SKIP_PATH = "/sec/networkaudio/av/mediaTrackControl"
_PLAYBACK_FEATURES = (
    MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
)

_SOUND_MODE_CODES = {name: code for code, name in SOUND_MODES.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SoundbarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the soundbar media player."""
    async_add_entities([SoundbarMediaPlayer(entry.runtime_data)])


class SoundbarMediaPlayer(SoundbarEntity, MediaPlayerEntity):
    """The soundbar as a media player: power, volume, input, sound mode."""

    _attr_name = None
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_supported_features = (
        MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_STEP
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.SELECT_SOURCE
        | MediaPlayerEntityFeature.SELECT_SOUND_MODE
    )
    # One step of the physical remote.
    _attr_volume_step = 0.01

    def __init__(self, coordinator: SoundbarCoordinator) -> None:
        super().__init__(coordinator, None)
        codes = SOUND_MODES_BY_MODEL.get(coordinator.model or "", list(SOUND_MODES))
        self._attr_sound_mode_list = [SOUND_MODES[code] for code in codes]
        options = coordinator.config_entry.options
        # Input code -> name shown, with the custom HDMI names if set.
        self._source_names = {**SOURCES, **REPORTED_SOURCES}
        for code, key in NAME_OPTIONS.items():
            if name := (options.get(key) or "").strip():
                self._source_names[code] = name
        shown = options.get(CONF_SOURCES, list(SOURCES))
        self._attr_source_list = [
            self._source_names[code] for code in SOURCES if code in shown
        ]
        self._source_codes = {name: code for code, name in self._source_names.items()}

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        features = self._attr_supported_features
        if self.coordinator.data.playback in ("PLAYING", "PAUSED"):
            features |= _PLAYBACK_FEATURES
        return features

    @property
    def state(self) -> MediaPlayerState:
        return (
            MediaPlayerState.ON if self.coordinator.data.power else MediaPlayerState.OFF
        )

    @property
    def volume_level(self) -> float:
        return self.coordinator.data.volume / 100

    @property
    def is_volume_muted(self) -> bool:
        return self.coordinator.data.muted

    @property
    def source(self) -> str | None:
        code = self.coordinator.data.source
        if not code:
            return None
        return self._source_names.get(code, code)

    @property
    def sound_mode(self) -> str | None:
        code = self.coordinator.data.sound_mode
        return SOUND_MODES.get(code, code) if code else None

    @property
    def media_content_type(self) -> MediaType | None:
        return MediaType.MUSIC if self.coordinator.data.track else None

    @property
    def media_title(self) -> str | None:
        track = self.coordinator.data.track
        return track.title if track else None

    @property
    def media_artist(self) -> str | None:
        track = self.coordinator.data.track
        return track.artist if track else None

    @property
    def media_album_name(self) -> str | None:
        track = self.coordinator.data.track
        return track.album if track else None

    @property
    def media_image_url(self) -> str | None:
        track = self.coordinator.data.track
        return track.cover if track else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data
        attributes = {"codec": data.codec}
        # The state stays "on": it says whether the bar is on, whatever plays.
        if data.playback:
            attributes["playback"] = data.playback.lower()
        return attributes

    async def _run(
        self, command: Callable[[], Awaitable[None]], **changes: Any
    ) -> None:
        """Send a command, show the expected state at once, then re-read the bar."""
        try:
            await command()
        except SoundbarError as err:
            raise HomeAssistantError(f"Soundbar command failed: {err}") from err
        if changes:
            self.coordinator.async_set_updated_data(
                replace(self.coordinator.data, **changes)
            )
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self) -> None:
        await self._run(lambda: self.coordinator.soundbar.set_power(True), power=True)

    async def async_turn_off(self) -> None:
        await self._run(lambda: self.coordinator.soundbar.set_power(False), power=False)

    async def async_set_volume_level(self, volume: float) -> None:
        level = round(volume * 100)
        await self._run(
            lambda: self.coordinator.soundbar.set_volume(level), volume=level
        )

    async def async_mute_volume(self, mute: bool) -> None:
        await self._run(lambda: self.coordinator.soundbar.set_mute(mute), muted=mute)

    async def async_select_source(self, source: str) -> None:
        code = self._source_codes.get(source, source)
        await self._run(
            lambda: self.coordinator.soundbar.select_source(code), source=code
        )

    async def async_select_sound_mode(self, sound_mode: str) -> None:
        code = _SOUND_MODE_CODES.get(sound_mode, sound_mode)
        await self._run(
            lambda: self.coordinator.soundbar.set_sound_mode(code), sound_mode=code
        )

    async def async_media_play(self) -> None:
        # A paused AirPlay stream ignores "play" and resumes on "playpause".
        if self.coordinator.data.playback == "PAUSED":
            await self.async_media_play_pause()

    async def async_media_pause(self) -> None:
        await self.coordinator.async_write(
            _PLAYBACK_PATH, {"modes": ["pause"]}, playback="PAUSED"
        )

    async def async_media_play_pause(self) -> None:
        paused = self.coordinator.data.playback == "PAUSED"
        await self.coordinator.async_write(
            _PLAYBACK_PATH,
            {"modes": ["playpause"]},
            resend=False,
            playback="PLAYING" if paused else "PAUSED",
        )

    async def async_media_next_track(self) -> None:
        await self.coordinator.async_write(
            _SKIP_PATH, {"modes": ["next"]}, resend=False
        )

    async def async_media_previous_track(self) -> None:
        await self.coordinator.async_write(
            _SKIP_PATH, {"modes": ["previous"]}, resend=False
        )
