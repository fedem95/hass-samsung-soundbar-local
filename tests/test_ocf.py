"""Tests for the OCF channel: port search, client, track, settings."""

from __future__ import annotations

import asyncio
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
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from smartthings_local.errors import SessionError, SessionTimeoutError

from custom_components.soundbar_local.const import DOMAIN, SCAN_INTERVAL
from custom_components.soundbar_local.ocf import (
    OcfAuthError,
    OcfClient,
    OcfError,
    OcfPortError,
    OcfRefusedError,
    Reading,
    Track,
    find_port,
    parse_identity,
    parse_key,
)

MP = "media_player.samsung_hw_q990d"
NIGHT = "switch.samsung_hw_q990d_night_mode"
WOOFER = "number.samsung_hw_q990d_subwoofer_level"
BASS = "number.samsung_hw_q990d_bass"
CENTER = "number.samsung_hw_q990d_center_level"
REAR = "number.samsung_hw_q990d_rear_level"
# Made up for the tests.
IDENTITY = "00112233-4455-6677-8899-aabbccddeeff"
KEY = base64.b64encode(bytes(range(16))).decode()
OPTIONS = {"sources": ["BT"], "ocf_identity": IDENTITY, "ocf_key": KEY}
SONG = Track("Song", "Artist", "Album")
SETTINGS = {
    "night_mode": 0,
    "voice_amplifier": 1,
    "woofer_level": 1,
    "bass": 2,
    "center_level": 0,
}

# Answers of a HW-Q990D with the rear speakers detached.
P = "x.com.samsung.networkaudio."
ANSWERS = {
    "advancedaudio": {P + "nightmode": 0, P + "voiceamplifier": 1, P + "bassboost": -1},
    "channelVolume": {
        P + "channelVolume": [
            {"name": "Spk_Center", "value": 0, "status": 1},
            {"name": "Spk_Rear", "value": 2, "status": 0},
        ]
    },
    "tone": {P + "bass": 2, P + "treble": 0},
    "woofer": {P + "woofer": 1, P + "connection": "on"},
    "playback": {P + "status": "PLAYING"},
    "audioTrackData": {"title": "Song", "artist": "Artist", "album": "Album"},
}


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


# Client -------------------------------------------------------------------


@pytest.fixture
def session() -> Generator[MagicMock]:
    """The DTLS session class; its instance is ``session.return_value``."""
    with patch("custom_components.soundbar_local.ocf.DtlsCoapSession") as session_class:
        fake = session_class.return_value
        fake.get.side_effect = lambda path, timeout: (
            0x45,
            cbor2.dumps(ANSWERS[path[-1]]),
        )
        fake.post.return_value = (0x44, b"")
        yield session_class


@pytest.fixture
def client() -> OcfClient:
    client = OcfClient("192.168.2.71", parse_identity(IDENTITY), parse_key(KEY))
    client.port = 50945
    return client


def test_client_reads_over_one_session(client: OcfClient, session: MagicMock) -> None:
    values = {
        "night_mode": 0,
        "voice_amplifier": 1,
        "woofer_level": 1,
        "bass": 2,
        "treble": 0,
        "center_level": 0,
    }
    assert client.read(False) == Reading(values)
    assert client.read(True) == Reading(values, SONG, "PLAYING")
    session.assert_called_once()
    client.close()
    session.return_value.close.assert_called_once()
    with pytest.raises(OcfError):
        client.read(False)


def test_client_missing_resources_are_not_errors(
    client: OcfClient, session: MagicMock
) -> None:
    session.return_value.get.side_effect = lambda path, timeout: (0x84, b"")
    assert client.read(True) == Reading()
    session.return_value.close.assert_not_called()


def test_client_reconnects_once(client: OcfClient, session: MagicMock) -> None:
    client.read(False)
    good = session.return_value.get.side_effect
    failures = [SessionTimeoutError()]

    def get(path, timeout):
        if failures:
            raise failures.pop()
        return good(path, timeout)

    session.return_value.get.side_effect = get
    assert client.read(True).track == SONG
    assert session.call_count == 2


def test_client_connection_errors(client: OcfClient, session: MagicMock) -> None:
    session.return_value.connect.side_effect = SessionTimeoutError()
    with pytest.raises(OcfPortError):
        client.read(False)
    session.return_value.connect.side_effect = SessionError()
    with pytest.raises(OcfAuthError):
        client.read(False)
    client.port = None
    with pytest.raises(OcfPortError):
        client.read(False)


def test_client_writes(client: OcfClient, session: MagicMock) -> None:
    fake = session.return_value
    client.write("/sec/a", {"x": 1})
    assert fake.post.call_args.args == (["sec", "a"], cbor2.dumps({"x": 1}))

    # Refused: the session is fine, so it stays.
    fake.post.return_value = (0x83, b"")
    with pytest.raises(OcfRefusedError, match=r"4\.03"):
        client.write("/sec/a", {"x": 1})
    refused = cbor2.dumps({"controlResponse": {"result": False}})
    fake.post.return_value = (0x44, refused)
    with pytest.raises(OcfRefusedError):
        client.write("/sec/a", {"x": 1})
    session.assert_called_once()

    # Lost answer: skipping a track must not be sent twice.
    fake.post.reset_mock()
    fake.post.side_effect = SessionTimeoutError()
    with pytest.raises(OcfError):
        client.write("/sec/a", {"x": 1}, resend=False)
    fake.post.assert_called_once()


# Home Assistant -----------------------------------------------------------


@pytest.fixture
def ocf(soundbar: AsyncMock) -> Generator[MagicMock]:
    """A fake client, with the bar streaming AirPlay."""
    soundbar.state.return_value = replace(
        soundbar.state.return_value, source="WIFI_AIRPLAY"
    )
    fake = MagicMock(port=None)
    fake.read.side_effect = lambda streaming: (
        Reading(SETTINGS, SONG, "PLAYING") if streaming else Reading(SETTINGS)
    )
    with patch("custom_components.soundbar_local.OcfClient", return_value=fake):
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


async def _call(hass: HomeAssistant, action: str, entity_id: str, **data) -> None:
    domain, service = action.split(".")
    await hass.services.async_call(
        domain, service, {"entity_id": entity_id, **data}, blocking=True
    )


async def test_track_over_wifi_settings_while_on(
    hass: HomeAssistant, soundbar: AsyncMock, ocf: MagicMock
) -> None:
    entry = await _setup(hass)
    state = hass.states.get(MP)
    assert state.state == "on"
    assert state.attributes["media_title"] == "Song"
    assert state.attributes["media_artist"] == "Artist"
    assert state.attributes["media_album_name"] == "Album"
    assert state.attributes["playback"] == "playing"
    assert hass.states.get(NIGHT).state == "off"
    assert hass.states.get(WOOFER).state == "1"
    assert hass.states.get(REAR).state == "unavailable"

    # TV: no track, but the settings stay and so does the session.
    soundbar.state.return_value = replace(soundbar.state.return_value, source="E_ARC")
    await _poll(hass)
    assert "media_title" not in hass.states.get(MP).attributes
    assert "playback" not in hass.states.get(MP).attributes
    assert hass.states.get(NIGHT).state == "off"
    ocf.disconnect.assert_not_called()

    soundbar.state.return_value = replace(soundbar.state.return_value, power=False)
    await _poll(hass, 2)
    assert hass.states.get(NIGHT).state == "unavailable"
    ocf.disconnect.assert_called()

    assert await hass.config_entries.async_unload(entry.entry_id)
    ocf.close.assert_called_once()


async def test_settings_are_written(hass: HomeAssistant, ocf: MagicMock) -> None:
    await _setup(hass)
    await _call(hass, "switch.turn_on", NIGHT)
    ocf.write.assert_called_with(
        "/sec/networkaudio/advancedaudio", {P + "nightmode": 1}, resend=True
    )
    assert hass.states.get(NIGHT).state == "on"
    await _call(hass, "number.set_value", WOOFER, value=-3)
    ocf.write.assert_called_with(
        "/sec/networkaudio/woofer", {P + "woofer": -3}, resend=True
    )
    await _call(hass, "number.set_value", CENTER, value=2)
    ocf.write.assert_called_with(
        "/sec/networkaudio/channelVolume",
        {P + "channelVolume": [{"name": "Spk_Center", "value": 2}]},
        resend=True,
    )
    assert hass.states.get(CENTER).state == "2"

    # The next poll shows what the bar really has.
    await _poll(hass)
    assert hass.states.get(NIGHT).state == "off"

    ocf.write.side_effect = OcfRefusedError("no")
    with pytest.raises(HomeAssistantError):
        await _call(hass, "switch.turn_on", NIGHT)
    assert hass.states.get(NIGHT).state == "off"


async def test_bass_leaves_the_subwoofer_alone(
    hass: HomeAssistant, ocf: MagicMock
) -> None:
    """The bar copies the bass to the subwoofer, so it is written back."""
    bar = dict(SETTINGS)

    def write(path: str, body: dict, *, resend: bool) -> None:
        for name, value in body.items():
            if name == P + "bass":
                bar["bass"] = bar["woofer_level"] = value
            elif name == P + "woofer":
                bar["woofer_level"] = value

    ocf.write.side_effect = write
    ocf.read.side_effect = lambda streaming: Reading(dict(bar))
    await _setup(hass)
    # Two actions at once: neither may take the copy for the level to keep.
    await asyncio.gather(
        _call(hass, "number.set_value", BASS, value=-6),
        _call(hass, "number.set_value", BASS, value=4),
    )
    await _poll(hass)
    assert hass.states.get(BASS).state == "4"
    assert hass.states.get(WOOFER).state == "1"
    assert bar == {**SETTINGS, "bass": 4}

    # The other levels do not touch it.
    ocf.write.reset_mock()
    await _call(hass, "number.set_value", CENTER, value=-6)
    ocf.write.assert_called_once()


async def test_playback_commands(hass: HomeAssistant, ocf: MagicMock) -> None:
    await _setup(hass)
    path = "/sec/networkaudio/av/mediaPlayback"
    await _call(hass, "media_player.media_play", MP)
    ocf.write.assert_not_called()  # already playing
    await _call(hass, "media_player.media_pause", MP)
    ocf.write.assert_called_with(path, {"modes": ["pause"]}, resend=True)
    assert hass.states.get(MP).attributes["playback"] == "paused"
    await _call(hass, "media_player.media_play", MP)
    ocf.write.assert_called_with(path, {"modes": ["playpause"]}, resend=False)
    assert hass.states.get(MP).attributes["playback"] == "playing"
    await _call(hass, "media_player.media_next_track", MP)
    ocf.write.assert_called_with(
        "/sec/networkaudio/av/mediaTrackControl", {"modes": ["next"]}, resend=False
    )


async def test_no_key_no_channel(hass: HomeAssistant, soundbar: AsyncMock) -> None:
    with patch("custom_components.soundbar_local.OcfClient") as client_class:
        await _setup(hass, {"sources": ["BT"]})
    client_class.assert_not_called()
    assert hass.states.get(NIGHT) is None
    assert hass.states.get(WOOFER) is None


async def test_port_is_searched_and_remembered(
    hass: HomeAssistant, ocf: MagicMock, hass_storage: dict
) -> None:
    def read(streaming: bool) -> Reading:
        if ocf.port is None:
            raise OcfPortError("unknown")
        return Reading(SETTINGS, SONG, "PLAYING")

    def search() -> int:
        ocf.port = 50945
        return 50945

    ocf.read.side_effect = read
    ocf.search.side_effect = search
    entry = await _setup(hass)
    await _poll(hass)
    assert hass.states.get(MP).attributes["media_title"] == "Song"
    ocf.search.assert_called_once()
    assert hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"] == {"port": 50945}

    # After a restart the stored port is used, without another search.
    ocf.port = None
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert ocf.port == 50945
    ocf.search.assert_called_once()


@pytest.mark.parametrize("error", [OcfPortError("gone"), OcfAuthError("no")])
async def test_failures_back_off_and_spare_the_player(
    hass: HomeAssistant, ocf: MagicMock, error: OcfError
) -> None:
    ocf.read.side_effect = error
    ocf.search.return_value = None
    await _setup(hass)
    for times in (1, 2, 3):
        await _poll(hass, times)
    state = hass.states.get(MP)
    assert state.state == "on"
    assert "media_title" not in state.attributes
    assert hass.states.get(NIGHT).state == "unavailable"
    ocf.read.assert_called_once()


async def test_options_keep_and_drop_the_key(
    hass: HomeAssistant, ocf: MagicMock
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
    assert entry.options == {**OPTIONS, "cover_lookup": False, "hdmi1_name": "PS5"}
    await configure()
    assert entry.options == {"sources": ["BT"], "cover_lookup": False}
