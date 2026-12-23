"""Tests for the track info channel."""

from __future__ import annotations

import base64
import socket
import threading
from collections.abc import Generator
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import cbor2
import pytest
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from smartthings_local.errors import SessionError, SessionTimeoutError

from custom_components.soundbar_local.const import DOMAIN, SCAN_INTERVAL
from custom_components.soundbar_local.tracks import (
    Track,
    TrackAuthError,
    TrackError,
    TrackPortError,
    TrackReader,
    find_port,
    parse_identity,
    parse_key,
)

MP = "media_player.samsung_hw_q990d"
# Made up for the tests.
IDENTITY = "00112233-4455-6677-8899-aabbccddeeff"
KEY = base64.b64encode(bytes(range(16))).decode()
OPTIONS = {"sources": ["BT"], "ocf_identity": IDENTITY, "ocf_key": KEY}
SONG = Track("Song", "Artist", "Album")


def test_parse_credentials() -> None:
    assert parse_identity(f" {IDENTITY} ").hex() == IDENTITY.replace("-", "")
    assert parse_key(KEY) == parse_key(bytes(range(16)).hex()) == bytes(range(16))
    for bad in ("", "hello", "00ff", base64.b64encode(b"short").decode()):
        with pytest.raises(ValueError):
            parse_key(bad)


# Port search --------------------------------------------------------------


@pytest.fixture
def udp_server(socket_enabled) -> Generator[tuple[int, dict]]:
    """A UDP server on localhost that answers what the test sets."""
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))
    server.settimeout(3)
    behaviour = {"reply": None}

    def serve() -> None:
        try:
            datagram, sender = server.recvfrom(2048)
        except OSError:
            return
        reply = behaviour["reply"]
        server.sendto(datagram if reply == "echo" else reply, sender)

    thread = threading.Thread(target=serve)
    thread.start()
    yield server.getsockname()[1], behaviour
    thread.join()
    server.close()


def test_find_port(udp_server) -> None:
    port, behaviour = udp_server
    body = b"\xfe\xff\x04abcd"
    size = len(body).to_bytes(3, "big")
    message = b"\x03" + size + bytes(5) + size + body
    behaviour["reply"] = (
        b"\x16\xfe\xff" + bytes(8) + len(message).to_bytes(2, "big") + message
    )
    ports = [port - 1, port]
    assert find_port("127.0.0.1", threading.Event(), ports, linger=1) == port


def test_find_port_ignores_an_echo(udp_server) -> None:
    port, behaviour = udp_server
    behaviour["reply"] = "echo"
    assert find_port("127.0.0.1", threading.Event(), [port], linger=0.3) is None


def test_find_port_stops(socket_enabled) -> None:
    stop = threading.Event()
    stop.set()
    assert find_port("127.0.0.1", stop) is None


# Reader -------------------------------------------------------------------


@pytest.fixture
def session() -> Generator[MagicMock]:
    """The DTLS session class; its instance is ``session.return_value``."""
    with patch(
        "custom_components.soundbar_local.tracks.DtlsCoapSession"
    ) as session_class:
        session_class.return_value.get.return_value = (
            0x45,
            cbor2.dumps({"title": "Song", "artist": "Artist", "album": "Album"}),
        )
        yield session_class


@pytest.fixture
def reader() -> TrackReader:
    reader = TrackReader("192.168.2.71", parse_identity(IDENTITY), parse_key(KEY))
    reader.port = 50945
    return reader


def test_reader_keeps_one_session(reader: TrackReader, session: MagicMock) -> None:
    assert reader.read() == SONG
    assert reader.read() == SONG
    session.assert_called_once()
    reader.close()
    session.return_value.close.assert_called_once()
    with pytest.raises(TrackError):
        reader.read()


def test_reader_reconnects_once(reader: TrackReader, session: MagicMock) -> None:
    reader.read()
    good = session.return_value.get.return_value
    session.return_value.get.side_effect = [SessionTimeoutError(), good]
    assert reader.read() == SONG
    assert session.call_count == 2


def test_reader_empty_title_and_errors(reader: TrackReader, session: MagicMock) -> None:
    fake = session.return_value
    fake.get.return_value = (0x45, cbor2.dumps({"title": "", "artist": ""}))
    assert reader.read() is None
    fake.get.return_value = (0x81, b"")
    with pytest.raises(TrackError, match=r"4\.01"):
        reader.read()
    fake.connect.side_effect = SessionTimeoutError()
    with pytest.raises(TrackPortError):
        reader.read()
    fake.connect.side_effect = SessionError()
    with pytest.raises(TrackAuthError):
        reader.read()
    reader.port = None
    with pytest.raises(TrackPortError):
        reader.read()


# Home Assistant -----------------------------------------------------------


@pytest.fixture
def tracks(soundbar: AsyncMock) -> Generator[MagicMock]:
    """A fake reader, with the bar streaming AirPlay."""
    soundbar.state.return_value = replace(
        soundbar.state.return_value, source="WIFI_AIRPLAY"
    )
    fake = MagicMock(port=None)
    fake.read.return_value = SONG
    with patch("custom_components.soundbar_local.TrackReader", return_value=fake):
        yield fake


async def _setup(hass: HomeAssistant, options: dict | None = None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, data={CONF_HOST: "192.168.2.71"}, options=options or OPTIONS
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def _poll(hass: HomeAssistant, times: int = 1) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + SCAN_INTERVAL * times)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_track_is_shown_only_over_wifi(
    hass: HomeAssistant, soundbar: AsyncMock, tracks: MagicMock
) -> None:
    entry = await _setup(hass)
    state = hass.states.get(MP)
    assert state.state == "on"
    assert state.attributes["media_title"] == "Song"
    assert state.attributes["media_artist"] == "Artist"
    assert state.attributes["media_album_name"] == "Album"

    soundbar.state.return_value = replace(soundbar.state.return_value, source="E_ARC")
    await _poll(hass)
    assert "media_title" not in hass.states.get(MP).attributes
    tracks.disconnect.assert_called()

    assert await hass.config_entries.async_unload(entry.entry_id)
    tracks.close.assert_called_once()


async def test_no_key_no_reader(hass: HomeAssistant, soundbar: AsyncMock) -> None:
    with patch("custom_components.soundbar_local.TrackReader") as reader_class:
        await _setup(hass, {"sources": ["BT"]})
    reader_class.assert_not_called()


async def test_port_is_searched_and_remembered(
    hass: HomeAssistant, tracks: MagicMock, hass_storage: dict
) -> None:
    def read() -> Track:
        if tracks.port is None:
            raise TrackPortError("unknown")
        return SONG

    def search() -> int:
        tracks.port = 50945
        return 50945

    tracks.read.side_effect = read
    tracks.search.side_effect = search
    entry = await _setup(hass)
    await _poll(hass)
    assert hass.states.get(MP).attributes["media_title"] == "Song"
    tracks.search.assert_called_once()
    assert hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"] == {"port": 50945}

    # After a restart the stored port is used, without another search.
    tracks.port = None
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert tracks.port == 50945
    tracks.search.assert_called_once()


@pytest.mark.parametrize("error", [TrackPortError("gone"), TrackAuthError("no")])
async def test_failures_back_off_and_spare_the_player(
    hass: HomeAssistant, tracks: MagicMock, error: TrackError
) -> None:
    tracks.read.side_effect = error
    tracks.search.return_value = None
    await _setup(hass)
    for times in (1, 2, 3):
        await _poll(hass, times)
    state = hass.states.get(MP)
    assert state.state == "on"
    assert "media_title" not in state.attributes
    tracks.read.assert_called_once()


async def test_options_keep_and_drop_the_key(
    hass: HomeAssistant, tracks: MagicMock
) -> None:
    entry = await _setup(hass, {"sources": ["BT"]})

    async def configure(**user_input: str) -> dict:
        form = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            form["flow_id"], {"sources": ["BT"], **user_input}
        )
        await hass.async_block_till_done(wait_background_tasks=True)
        return result

    result = await configure(ocf_identity="nope", ocf_key="nope")
    assert result["errors"] == {
        "ocf_identity": "invalid_identity",
        "ocf_key": "invalid_key",
    }
    result = await configure(ocf_identity=IDENTITY)
    assert result["errors"] == {"ocf_key": "invalid_key"}

    result = await configure(ocf_identity=IDENTITY, ocf_key=KEY)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {**OPTIONS, "cover_lookup": False}
    await configure(ocf_identity=IDENTITY, hdmi1_name="PS5")
    assert entry.options == {
        **OPTIONS,
        "cover_lookup": False,
        "hdmi1_name": "PS5",
    }
    await configure()
    assert entry.options == {"sources": ["BT"], "cover_lookup": False}
