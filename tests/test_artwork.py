"""Tests for the cover lookup."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pytest
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.soundbar_local.artwork import find_cover, pick_cover
from custom_components.soundbar_local.const import DOMAIN, SCAN_INTERVAL
from custom_components.soundbar_local.ocf import Reading, Track

MP = "media_player.samsung_hw_q990d"
OPTIONS = {
    "sources": ["BT"],
    "ocf_identity": "00112233-4455-6677-8899-aabbccddeeff",
    "ocf_key": "00" * 16,
}


def _song(artist: str, title: str, album: str, cover: str) -> dict:
    return {
        "artistName": artist,
        "trackName": title,
        "collectionName": album,
        "artworkUrl100": f"https://img.example/{cover}/100x100bb.jpg",
    }


@pytest.mark.parametrize(
    ("track", "cover"),
    [
        (Track("Song (2017 Remaster)", "Beyoncé", "Other"), "single"),
        (Track("Song", "Beyonce & Friends", "The Album"), "album"),
        (Track("Song - Live", "BEYONCÉ", None), "single"),
        (Track("Another Song", "Beyoncé", None), None),
        (Track("Song", "Bey", None), None),
        (Track("Song", None, None), None),
    ],
)
def test_pick_cover(track: Track, cover: str | None) -> None:
    results = [
        _song("Tribute Band", "Song", "The Album", "wrong"),
        _song("Beyoncé", "Song", "Song - Single", "single"),
        _song("Beyoncé", "Song", "The Album", "album"),
        {"artistName": "Beyoncé", "trackName": "Song"},
    ]
    expected = cover and f"https://img.example/{cover}/600x600bb.jpg"
    assert pick_cover(track, results) == expected


async def test_find_cover_survives_errors() -> None:
    session = MagicMock()
    session.get = AsyncMock(side_effect=aiohttp.ClientError)
    assert await find_cover(session, Track("Song", "Artist", None), "IT") is None
    session.get = AsyncMock()
    session.get.return_value.raise_for_status = MagicMock()
    session.get.return_value.text.return_value = "not json"
    assert await find_cover(session, Track("Song", "Artist", None), "IT") is None
    assert session.get.call_args.kwargs["params"]["term"] == "Artist Song"


@pytest.fixture
def streaming(soundbar: AsyncMock):
    """AirPlay with a track, and a fake lookup."""
    soundbar.state.return_value = replace(
        soundbar.state.return_value, source="WIFI_AIRPLAY"
    )
    reader = MagicMock(port=50945)
    reader.read.return_value = Reading(track=Track("Song", "Artist", "Album"))
    with (
        patch("custom_components.soundbar_local.OcfClient", return_value=reader),
        patch(
            "custom_components.soundbar_local.coordinator.find_cover",
            AsyncMock(return_value="https://img.example/600x600bb.jpg"),
        ) as lookup,
    ):
        yield reader, lookup


async def _setup(hass: HomeAssistant, **options: bool) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "192.168.2.71"},
        options={**OPTIONS, **options},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_off_by_default(hass: HomeAssistant, streaming) -> None:
    await _setup(hass)
    streaming[1].assert_not_called()
    state = hass.states.get(MP)
    assert state.attributes["media_title"] == "Song"
    assert "entity_picture" not in state.attributes


async def test_one_lookup_per_track(hass: HomeAssistant, streaming) -> None:
    reader, lookup = streaming
    await _setup(hass, cover_lookup=True)
    # Home Assistant fetches the picture and serves it itself.
    assert hass.states.get(MP).attributes["entity_picture"].startswith(
        "/api/media_player_proxy/"
    )
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL)
    await hass.async_block_till_done()
    lookup.assert_awaited_once()

    lookup.return_value = None
    reader.read.return_value = Reading(track=Track("Next", "Artist", "Album"))
    for times in (2, 3):
        async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL * times)
        await hass.async_block_till_done()
    assert lookup.await_count == 2
    assert "entity_picture" not in hass.states.get(MP).attributes
