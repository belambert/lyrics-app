"""Fetches time-synced lyrics from LRCLIB (https://lrclib.net) and parses LRC.

Checks a GitHub repo of our own LRC files first, and falls back to plain lyrics
from lyrics.ovh when LRCLIB doesn't have the song.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import httpx

Note = Callable[[str], None]

LRCLIB = "https://lrclib.net/api"
LYRICS_OVH = "https://api.lyrics.ovh/v1"
USER_AGENT = "lyrics-app/0.1 (personal project)"
LYRICS_REPO = os.getenv("LYRICS_REPO", "belambert/lrc-lyrics")  # empty turns it off

_TS = re.compile(r"\[(\d{1,3}):(\d{1,2}(?:[.:]\d{1,3})?)\]")
_WORD_TS = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")  # enhanced-LRC word stamps
_OFFSET = re.compile(r"^\[offset:\s*([+-]?\d+)\s*\]$", re.I)


def parse_lrc(text: str) -> list[dict[str, Any]]:
    """'[01:02.50] some words' -> [{'t': 62500, 'text': 'some words'}], sorted by time."""
    offset = 0
    lines: list[dict[str, Any]] = []
    for raw in text.splitlines():
        raw = raw.strip()
        if m := _OFFSET.match(raw):
            offset = int(m.group(1))
            continue
        stamps, pos = [], 0
        while m := _TS.match(raw, pos):  # a line can carry several timestamps
            secs = float(m.group(2).replace(":", "."))
            stamps.append(round((int(m.group(1)) * 60 + secs) * 1000))
            pos = m.end()
        if not stamps:
            continue  # metadata tags like [ar:...] or junk
        words = _WORD_TS.sub("", raw[pos:]).strip()
        lines.extend({"t": t, "text": words} for t in stamps)
    lines.sort(key=lambda l: l["t"])
    if offset:  # LRC spec: positive offset means lyrics should appear sooner
        for l in lines:
            l["t"] = max(0, l["t"] - offset)
    return lines


def parse_plain(text: str) -> list[dict[str, Any]]:
    return [{"t": None, "text": l.strip()} for l in text.splitlines()]


def _clean_title(title: str) -> str:
    """'Song - Remastered 2011' / 'Song (feat. X)' -> 'Song'."""
    title = re.sub(r"\s+-\s+.*$", "", title)
    title = re.sub(r"\s*[\(\[](feat|ft|with|from)\.?\s[^\)\]]*[\)\]]", "", title, flags=re.I)
    return title.strip()


def _has_lyrics(d: dict | None) -> bool:
    return bool(d and (d.get("syncedLyrics") or d.get("plainLyrics") or d.get("instrumental")))


def _pick_best(results: list[dict], duration_s: float) -> dict | None:
    candidates = [r for r in results if _has_lyrics(r)]
    if not candidates:
        return None

    def score(r: dict) -> tuple:
        diff = abs((r.get("duration") or 0) - duration_s)
        return (diff > 5, not r.get("syncedLyrics"), diff)  # close length first, then synced

    best = min(candidates, key=score)
    return best if abs((best.get("duration") or 0) - duration_s) <= 15 else None


async def _get(
    client: httpx.AsyncClient, path: str, params: dict[str, Any], note: Note
) -> httpx.Response:
    """GET with retries on 5xx (LRCLIB sometimes answers 503 'server is busy').

    Raises if it still fails, so an outage isn't mistaken for 'no lyrics exist'.
    """
    for attempt in range(6):
        r = await client.get(f"{LRCLIB}/{path}", params=params)
        if r.status_code < 500:
            return r
        if attempt < 5:
            wait = 2 * (attempt + 1)
            note(f"LRCLIB is busy (HTTP {r.status_code}), retrying in {wait}s")
            await asyncio.sleep(wait)
    raise RuntimeError(f"LRCLIB unavailable (HTTP {r.status_code}); try again shortly")


async def _fetch_lrclib(track: dict[str, Any], note: Note) -> dict[str, Any] | None:
    duration_s = track["duration_ms"] / 1000
    async with httpx.AsyncClient(
        timeout=20, headers={"User-Agent": USER_AGENT}, follow_redirects=True
    ) as client:
        data = None
        # 1) exact lookup (fast, best match when metadata lines up)
        note("Looking for an exact match on LRCLIB")
        r = await _get(
            client,
            "get",
            {
                "track_name": track["name"],
                "artist_name": track["artist"],
                "album_name": track["album"],
                "duration": round(duration_s),
            },
            note,
        )
        if r.status_code == 200 and _has_lyrics(r.json()):
            data = r.json()

        # 2) fuzzy search with a cleaned-up title
        if data is None:
            for how, params in (
                (
                    "title and artist",
                    {"track_name": _clean_title(track["name"]), "artist_name": track["artist"]},
                ),
                ("keywords", {"q": f"{_clean_title(track['name'])} {track['artist']}"}),
            ):
                note(f"Searching LRCLIB by {how}")
                r = await _get(client, "search", params, note)
                if r.status_code == 200 and (data := _pick_best(r.json(), duration_s)):
                    break

    if data is None:
        return None
    if data.get("instrumental"):
        return {"synced": False, "instrumental": True, "lines": [], "source_id": data.get("id")}
    if data.get("syncedLyrics"):
        return {
            "synced": True,
            "instrumental": False,
            "lines": parse_lrc(data["syncedLyrics"]),
            "source_id": data.get("id"),
        }
    return {
        "synced": False,
        "instrumental": False,
        "lines": parse_plain(data["plainLyrics"]),
        "source_id": data.get("id"),
    }


async def _fetch_repo(track: dict[str, Any], note: Note) -> dict[str, Any] | None:
    """Synced lyrics from LYRICS_REPO's lyrics/<spotify id>.lrc; None if absent or unreachable."""
    prefix = "spotify:track:"
    if not LYRICS_REPO or not track.get("id", "").startswith(prefix):
        return None
    id = track["id"].removeprefix(prefix)

    note(f"Checking {LYRICS_REPO} on GitHub")
    url = f"https://raw.githubusercontent.com/{LYRICS_REPO}/main/lyrics/{id}.lrc"
    try:
        async with httpx.AsyncClient(timeout=10, headers={"User-Agent": USER_AGENT}) as client:
            r = await client.get(url)
    except httpx.HTTPError as ex:  # GitHub being down shouldn't block LRCLIB
        note(f"GitHub unreachable ({type(ex).__name__}), skipping")
        return None
    if r.status_code != 200:
        if r.status_code != 404:
            note(f"GitHub answered HTTP {r.status_code}, skipping")
        return None
    if not (lines := parse_lrc(r.text)):
        return None
    return {"synced": True, "instrumental": False, "lines": lines, "source": "github"}


def _clean_ovh(text: str) -> str:
    """lyrics.ovh sometimes starts with a 'Paroles de la chanson X par Y' line and uses CRLF."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").strip().split("\n")
    if lines and lines[0].lower().startswith("paroles de la chanson"):
        lines = lines[1:]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


async def _fetch_ovh(track: dict[str, Any]) -> dict[str, Any] | None:
    """Plain (unsynced) lyrics from lyrics.ovh; None if missing or the service is unreachable."""
    title = _clean_title(track["name"])
    try:
        async with httpx.AsyncClient(
            timeout=15, headers={"User-Agent": USER_AGENT}, follow_redirects=True
        ) as client:
            r = await client.get(
                f"{LYRICS_OVH}/{quote(track['artist'], safe='')}/{quote(title, safe='')}"
            )
        text = _clean_ovh(r.json().get("lyrics") or "") if r.status_code == 200 else ""
    except (httpx.HTTPError, ValueError):
        return None
    if not text:
        return None
    return {
        "synced": False,
        "instrumental": False,
        "lines": parse_plain(text),
        "source": "lyrics.ovh",
    }


async def fetch_lyrics(track: dict[str, Any], note: Note = lambda _: None) -> dict[str, Any] | None:
    """Returns {'synced', 'instrumental', 'lines', ...} or None if not found.

    LYRICS_REPO on GitHub first, then LRCLIB (both time-synced); lyrics.ovh as a
    plain-text fallback when LRCLIB has nothing or is down. If LRCLIB errored and
    the fallback finds nothing too, the LRCLIB error is raised so an outage isn't
    reported as 'not found'. `note` is called with a short description as each
    step starts.
    """
    if found := await _fetch_repo(track, note):
        return found
    lrclib_error: Exception | None = None
    try:
        if found := await _fetch_lrclib(track, note):
            return found
    except RuntimeError as ex:  # LRCLIB still failing after its retries
        lrclib_error = ex
    note("Trying lyrics.ovh (plain lyrics only)")
    if found := await _fetch_ovh(track):
        return found
    if lrclib_error:
        raise lrclib_error
    return None


# Original placeholder lyrics for the mock player (LYRICS_MOCK=1).
MOCK_LRC = """\
[00:02.00]La ciudad se apaga lentamente
[00:06.50]y las farolas cuentan lo que callo
[00:11.00]camino sola por la avenida
[00:15.50]con tu nombre guardado en el bolsillo
[00:20.00]
[00:22.00]Ay, la noche no tiene prisa
[00:26.50]el café se enfría sobre la mesa
[00:31.00]si mañana vuelves con la brisa
[00:35.50]dejaré la puerta entreabierta
[00:40.00]
[00:42.00]La ciudad se apaga lentamente
[00:46.50]y yo aprendo a esperar
[00:51.00]
"""

MOCK_TRANSLATION = {
    "language_code": "es",
    "language_name": "Spanish",
    "is_target_language": False,
    "translations": [
        "The city slowly goes dark",
        "and the streetlights tell what I keep quiet",
        "I walk alone down the avenue",
        "with your name tucked in my pocket",
        "",
        "Oh, the night is in no hurry",
        "the coffee goes cold on the table",
        "if you come back tomorrow with the breeze",
        "I'll leave the door ajar",
        "",
        "The city slowly goes dark",
        "and I'm learning how to wait",
        "",
    ],
    "romanized": None,
    "model": "mock",
}
