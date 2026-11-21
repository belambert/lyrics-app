"""Fetches time-synced lyrics from LRCLIB (https://lrclib.net) and parses LRC.

Checks a GitHub repo of our own LRC files first.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Literal

import httpx

from .models import Line, LyricsResult, Step, Track, TranslationResult

LRCLIB = "https://lrclib.net/api"
LRCLIB_TIMEOUT_S = 20

_TS = re.compile(r"\[(\d{1,3}):(\d{1,2}(?:[.:]\d{1,3})?)\]")
_WORD_TS = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")  # enhanced-LRC word stamps
_OFFSET = re.compile(r"^\[offset:\s*([+-]?\d+)\s*\]$", re.I)


def parse_lrc(text: str) -> list[Line]:
    """'[01:02.50] some words' -> [{'t': 62500, 'text': 'some words'}], sorted by time."""
    offset = 0
    timed: list[tuple[int, str]] = []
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
        timed.extend((t, words) for t in stamps)
    timed.sort(key=lambda s: s[0])
    # LRC spec: a positive offset means lyrics should appear sooner
    return [{"t": max(0, t - offset), "text": words} for t, words in timed]


def parse_plain(text: str) -> list[Line]:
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


class Log:
    """A lookup's attempts, for the page: what was tried, with which terms, and how it went."""

    def __init__(self) -> None:
        self.steps: list[Step] = []
        self._start = time.monotonic()

    def attempt(self, source: str, method: str, query: str) -> Step:
        step: Step = {
            "t": round(time.monotonic() - self._start, 1),
            "source": source,
            "method": method,
            "query": query,
            "outcome": "trying",
        }
        self.steps.append(step)
        return step


async def fetch_lyrics(
    track: Track, log: Log | None = None, *, repo: str, client: httpx.AsyncClient
) -> LyricsResult | None:
    """The track's lyrics, or None if not found.

    `repo` on GitHub first (skipped if empty), then LRCLIB. Raises if LRCLIB is down, so an
    outage isn't reported as 'not found'. Each attempt is added to `log` as it starts.
    """
    log = log or Log()
    return await fetch_repo(track, log, repo=repo, client=client) or await _fetch_lrclib(
        track, log, client
    )


async def fetch_repo(
    track: Track, log: Log, *, repo: str, client: httpx.AsyncClient
) -> LyricsResult | None:
    """Synced lyrics from `repo`'s lyrics/<spotify id>.lrc; None if absent or unreachable.

    Tries the release that was asked for too, when Spotify played another.
    """
    if not repo:
        return None
    for id in (track.get("linked_id"), track.get("id")):
        if id and id.startswith("spotify:track:"):
            if result := await _fetch_lrc(id, log, repo, client):
                return result
    return None


async def _fetch_lrc(
    id: str, log: Log, repo: str, client: httpx.AsyncClient
) -> LyricsResult | None:
    path = f"lyrics/{id.removeprefix('spotify:track:')}.lrc"
    step = log.attempt("GitHub", f"LRC file in {repo}", path)
    try:
        r = await client.get(f"https://raw.githubusercontent.com/{repo}/main/{path}")
    except httpx.HTTPError as ex:  # GitHub being down shouldn't block LRCLIB
        finish(step, "failed", f"unreachable ({type(ex).__name__})")
        return None
    if r.status_code != 200:
        if r.status_code == 404:
            finish(step, "missed", "no such file")
        else:
            finish(step, "failed", f"HTTP {r.status_code}")
        return None
    if not (lines := parse_lrc(r.text)):
        finish(step, "missed", "file has no timed lines")
        return None
    finish(step, "found", f"{len(lines)} timed lines")
    return {"synced": True, "instrumental": False, "lines": lines, "source": "github"}


async def _fetch_lrclib(track: Track, log: Log, client: httpx.AsyncClient) -> LyricsResult | None:
    duration_s = track["duration_ms"] / 1000

    # 1) exact lookup (fast, best match when metadata lines up)
    params: dict[str, Any] = {
        "track_name": track["name"],
        "artist_name": track["artist"],
        "album_name": track["album"],
        "duration": round(duration_s),
    }
    step = log.attempt("LRCLIB", "exact match", _terms(params))
    r = await _get(client, "get", params, step)
    data = r.json() if r.status_code == 200 and _has_lyrics(r.json()) else None
    _report(step, data, "no exact match")

    # 2) fuzzy search with a cleaned-up title
    title = _clean_title(track["name"])
    searches = (
        ("search by title and artist", {"track_name": title, "artist_name": track["artist"]}),
        ("keyword search", {"q": f"{title} {track['artist']}"}),
    )
    for method, params in searches:
        if data:
            break
        step = log.attempt("LRCLIB", method, _terms(params))
        r = await _get(client, "search", params, step)
        results = r.json() if r.status_code == 200 else []
        data = _pick_best(results, duration_s)
        miss = (
            f"{len(results)} results, none close to the song's length" if results else "no results"
        )
        _report(step, data, miss)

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


def finish(step: Step, outcome: Literal["found", "missed", "failed"], detail: str) -> None:
    """Record how an attempt went."""
    step["outcome"], step["detail"] = outcome, detail


def _terms(params: dict[str, Any]) -> str:
    return " · ".join(f"{k}: {v}" for k, v in params.items())


def _report(step: Step, data: dict | None, miss: str) -> None:
    if not data:
        finish(step, "missed", miss)
        return
    kind = "synced" if data.get("syncedLyrics") else "plain, not synced"
    if data.get("instrumental"):
        kind = "instrumental"
    finish(step, "found", f"LRCLIB #{data.get('id')}, {kind}")


async def _get(
    client: httpx.AsyncClient, path: str, params: dict[str, Any], step: Step
) -> httpx.Response:
    """GET with retries on 5xx (LRCLIB sometimes answers 503 'server is busy').

    Raises if it still fails, so an outage isn't mistaken for 'no lyrics exist'.
    """
    for attempt in range(6):
        r = await client.get(
            f"{LRCLIB}/{path}", params=params, timeout=LRCLIB_TIMEOUT_S, follow_redirects=True
        )
        if r.status_code < 500:
            return r
        if attempt < 5:
            wait = 2 * (attempt + 1)
            step["detail"] = f"busy (HTTP {r.status_code}), retrying in {wait}s"
            await asyncio.sleep(wait)
    raise RuntimeError(f"LRCLIB unavailable (HTTP {r.status_code}); try again shortly")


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

MOCK_TRANSLATION: TranslationResult = {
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
