"""Track info (title, artist, album) over the soundbar's local OCF channel.

The IP control API on port 1516 says nothing about the track. The bar also
serves CoAP over DTLS on the LAN, and ``/sec/networkaudio/av/audioTrackData``
there has it. Observed on a HW-Q990D:
- it refuses client certificates and accepts the owner's pre-shared key: the
  identity is the owner UUID (16 raw bytes), the key is 16 bytes;
- the DTLS port is picked at random at every power-up (it survives standby)
  and nothing announces it, so it has to be searched for;
- with AirPlay the thumbnail is empty and the duration is 0.

Everything here blocks: call it from an executor thread.
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
import socket
import struct
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

import cbor2
from smartthings_local.errors import (
    EndpointError,
    SessionTimeoutError,
    SmartThingsLocalError,
)
from smartthings_local.protocol.auth import PskAuth
from smartthings_local.protocol.dtls_session import DtlsCoapSession

_LOGGER = logging.getLogger(__name__)

_TRACK_PATH = ["sec", "networkaudio", "av", "audioTrackData"]
_CONTENT = 0x45  # CoAP 2.05
_CONNECT_TIMEOUT = 5.0
_READ_TIMEOUT = 4.0

# Linux hands out ephemeral ports from this range.
SEARCH_PORTS = range(32768, 61000)
_SEARCH_RATE = 450  # datagrams per second: about a minute for the whole range
_SEARCH_LINGER = 2.0


class TrackError(Exception):
    """The track could not be read this time."""


class TrackPortError(TrackError):
    """Nothing answers on the port: it moved, or was never known."""


class TrackAuthError(TrackError):
    """The bar answered and refused the session (wrong identity or key?)."""


@dataclass(frozen=True, slots=True)
class Track:
    """What is playing."""

    title: str
    artist: str | None
    album: str | None
    # Never from the bar, see artwork.py.
    cover: str | None = None


def parse_identity(text: str) -> bytes:
    """Owner UUID -> 16 raw bytes. Raises ValueError."""
    return UUID(text.strip()).bytes


def parse_key(text: str) -> bytes:
    """Key in hex or base64 -> 16 or 32 raw bytes. Raises ValueError."""
    text = text.strip()
    try:
        key = bytes.fromhex(text)
    except ValueError:
        try:
            key = base64.b64decode(text, validate=True)
        except binascii.Error as err:
            raise ValueError("not hex or base64") from err
    if len(key) not in (16, 32):
        raise ValueError("the key must be 16 or 32 bytes")
    return key


def _client_hello() -> bytes:
    """A DTLS 1.2 ClientHello; only the answer to it matters."""
    ciphers = struct.pack(">3H", 0xC037, 0xC02B, 0x00FF)
    extensions = b"".join(
        struct.pack(">HH", kind, len(value)) + value
        for kind, value in (
            (10, b"\x00\x02\x00\x17"),  # groups: P-256
            (11, b"\x01\x00"),  # uncompressed points
            (13, b"\x00\x04\x04\x03\x04\x01"),  # ECDSA and RSA with SHA-256
        )
    )
    body = (
        b"\xfe\xfd"
        + os.urandom(32)
        + b"\x00\x00"  # no session id, no cookie
        + struct.pack(">H", len(ciphers))
        + ciphers
        + b"\x01\x00"  # no compression
        + struct.pack(">H", len(extensions))
        + extensions
    )
    length = len(body).to_bytes(3, "big")
    handshake = b"\x01" + length + b"\x00\x00" + b"\x00\x00\x00" + length + body
    return (
        b"\x16\xfe\xff" + bytes(8) + struct.pack(">H", len(handshake)) + handshake
    )


def _is_server_reply(datagram: bytes) -> bool:
    """HelloVerifyRequest or ServerHello. An echoed ClientHello is neither."""
    return (
        len(datagram) > 13
        and datagram[0] == 22
        and datagram[1] == 0xFE
        and datagram[13] in (2, 3)
    )


def find_port(
    host: str,
    stop: threading.Event,
    ports: Iterable[int] = SEARCH_PORTS,
    linger: float = _SEARCH_LINGER,
) -> int | None:
    """Send one ClientHello per port and return the port that answers.

    The server replies with a stateless cookie request, so no session is left
    open on the bar.
    """
    address = socket.gethostbyname(host)
    hello = _client_hello()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setblocking(False)

        def answer() -> int | None:
            while True:
                try:
                    datagram, sender = sock.recvfrom(2048)
                except BlockingIOError:
                    return None
                except ConnectionError:
                    continue  # ICMP error from a closed port
                if sender[0] == address and _is_server_reply(datagram):
                    return sender[1]

        start = time.monotonic()
        for count, port in enumerate(ports, 1):
            if stop.is_set():
                return None
            try:
                sock.sendto(hello, (address, port))
            except (BlockingIOError, ConnectionError):
                pass
            if found := answer():
                return found
            ahead = start + count / _SEARCH_RATE - time.monotonic()
            if ahead > 0:
                time.sleep(ahead)
        end = time.monotonic() + linger
        while time.monotonic() < end and not stop.is_set():
            if found := answer():
                return found
            time.sleep(0.02)
    return None


class TrackReader:
    """Reads the track over one DTLS session, kept open between reads."""

    def __init__(self, host: str, identity: bytes, key: bytes) -> None:
        self.host = host
        self.port: int | None = None
        self._auth = PskAuth(identity=identity, key=key)
        self._session: DtlsCoapSession | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def read(self) -> Track | None:
        """Return the current track, or None when the bar names none."""
        with self._lock:
            if self._stop.is_set():
                raise TrackError("closed")
            if self._session is not None:
                try:
                    return self._get(self._session)
                except TrackError as err:
                    # The bar drops the session when it restarts.
                    _LOGGER.debug("Track session lost, reconnecting: %s", err)
                    self._disconnect()
            session = self._connect()
            try:
                return self._get(session)
            except TrackError:
                self._disconnect()
                raise

    def search(self) -> int | None:
        """Look for the DTLS port and remember it. Takes up to a minute."""
        try:
            port = find_port(self.host, self._stop)
        except OSError as err:
            _LOGGER.debug("Track port search failed: %s", err)
            return None
        if port is not None:
            self.port = port
        return port

    def disconnect(self) -> None:
        """Close the session; the next read opens a new one."""
        with self._lock:
            self._disconnect()

    def close(self) -> None:
        """Stop a running search and close for good."""
        self._stop.set()
        self.disconnect()

    def _connect(self) -> DtlsCoapSession:
        if self.port is None:
            raise TrackPortError("port not known yet")
        session = DtlsCoapSession(self.host, self.port, auth=self._auth)
        try:
            session.connect(timeout=_CONNECT_TIMEOUT)
            session.start_reader()
        except (SessionTimeoutError, EndpointError) as err:
            session.close()
            raise TrackPortError(f"no answer on port {self.port}") from err
        except SmartThingsLocalError as err:
            session.close()
            raise TrackAuthError("session refused") from err
        self._session = session
        return session

    def _disconnect(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None

    @staticmethod
    def _get(session: DtlsCoapSession) -> Track | None:
        try:
            code, body = session.get(_TRACK_PATH, timeout=_READ_TIMEOUT)
        except SmartThingsLocalError as err:
            raise TrackError(f"read failed: {type(err).__name__}") from err
        if code != _CONTENT:
            raise TrackError(f"read refused with code {code >> 5}.{code & 31:02d}")
        try:
            data = cbor2.loads(body)
        except (cbor2.CBORDecodeError, ValueError) as err:
            raise TrackError("unreadable answer") from err
        if not isinstance(data, dict) or not data.get("title"):
            return None
        return Track(
            title=str(data["title"]),
            artist=str(data.get("artist") or "") or None,
            album=str(data.get("album") or "") or None,
        )
