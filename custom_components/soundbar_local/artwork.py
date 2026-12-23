"""Cover lookup in Apple's public iTunes search.

AirPlay gives the bar no artwork. This asks Apple for it by artist and title,
so it leaves the LAN: it runs only when turned on in the options. No account
or key is needed.
"""

from __future__ import annotations

import asyncio
import json
import re
import unicodedata

import aiohttp

from .tracks import Track

_URL = "https://itunes.apple.com/search"
_TIMEOUT = 3
_EXTRAS = re.compile(r"\s*[(\[].*?[)\]]|\s+-\s.*$")


def _words(text: str) -> str:
    """Lower-case words only, without accents or punctuation."""
    plain = "".join(
        char
        for char in unicodedata.normalize("NFKD", text.casefold())
        if not unicodedata.combining(char)
    )
    return " ".join(re.findall(r"\w+", plain))


def _bare(title: str) -> str:
    """Drop "(2017 Remaster)", "[Live]", " - Single Version" and the like."""
    return _EXTRAS.sub("", title).strip() or title


def pick_cover(track: Track, results: list[dict]) -> str | None:
    """Cover of the best match; None unless both artist and title agree."""
    artist, title = _words(track.artist or ""), _words(_bare(track.title))
    if not artist or not title:
        return None
    best: tuple[int, str] | None = None
    for song in results:
        cover = song.get("artworkUrl100")
        found = _words(song.get("artistName") or "")
        same_artist = found and (
            f" {artist} " in f" {found} " or f" {found} " in f" {artist} "
        )
        if (
            not cover
            or not same_artist
            or _words(_bare(song.get("trackName") or "")) != title
        ):
            continue
        # The same album wins, then the same edition of the song, then order.
        album = _words(song.get("collectionName") or "")
        score = 2 * (album == _words(track.album or "")) + (
            _words(song["trackName"]) == _words(track.title)
        )
        if best is None or score > best[0]:
            best = (score, cover)
    return best[1].replace("100x100", "600x600") if best else None


async def find_cover(
    session: aiohttp.ClientSession, track: Track, country: str
) -> str | None:
    """Search once. None when nothing matches or Apple does not answer."""
    if not track.artist:
        return None
    try:
        async with asyncio.timeout(_TIMEOUT):
            resp = await session.get(
                _URL,
                params={
                    "term": f"{track.artist} {_bare(track.title)}",
                    "entity": "song",
                    "country": country,
                    "limit": "25",
                },
            )
            resp.raise_for_status()
            # Sent as text/javascript, so resp.json() would refuse it.
            data = json.loads(await resp.text())
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return None
    return pick_cover(track, data.get("results") or [])
