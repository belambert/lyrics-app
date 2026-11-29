"""Fetches time-synced lyrics from LRCLIB (https://lrclib.net) and parses LRC.

Checks a GitHub repo of our own LRC files first.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Literal

import httpx

from .models import Candidate, Line, LyricsResult, Step, Track

LRCLIB = "https://lrclib.net/api"
LRCLIB_TIMEOUT_S = 20
MAX_DIFF_S = 15  # a result further off in length is usually another version, with other timings

_TS = re.compile(r"\[(\d{1,3}):(\d{1,2}(?:[.:]\d{1,3})?)\]")
_WORD_TS = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")  # enhanced-LRC word stamps
_OFFSET = re.compile(r"^\[offset:\s*([+-]?\d+)\s*\]$", re.I)
_ARTIST_SEP = re.compile(r"\s*(?:[,&/;]|\b(?:feat|ft)\.?\s|\bx\b)\s*", re.I)  # "A, B & C feat. D"


async def fetch_lyrics(
    track: Track, log: Log | None = None, *, repo: str, client: httpx.AsyncClient
) -> LyricsResult | None:
    """The track's lyrics, or None if not found.

    `repo` on GitHub first (skipped if empty), then LRCLIB. Raises if LRCLIB is down, so an
    outage isn't reported as 'not found'. Each attempt is added to `log` as it starts.
    """
    log = log or Log()
    return await fetch_custom(track, log, repo=repo, client=client) or await _fetch_lrclib(
        track, log, client
    )


async def fetch_custom(
    track: Track, log: Log, *, repo: str, client: httpx.AsyncClient
) -> LyricsResult | None:
    """Synced lyrics from `repo`'s lyrics/<spotify id>.lrc; None if absent or unreachable.

    Tries the release that was asked for too, when Spotify played another.
    """
    if not repo:
        return None
    for id in (track.get("linked_id"), track.get("id")):
        if id and id.startswith("spotify:track:"):
            if result := await _fetch_custom_lrc(id, log, repo, client):
                return result
    return None


async def _fetch_custom_lrc(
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
    """The best of all LRCLIB queries' results; raises if LRCLIB failed and nothing was found."""
    title = _clean_title(track["name"])
    queries: tuple[tuple[str, str, dict[str, Any]], ...] = (
        (
            "exact match",
            "get",
            {
                "track_name": track["name"],
                "artist_name": track["artist"],
                "album_name": track["album"],
                "duration": round(track["duration_ms"] / 1000),
            },
        ),
        (
            "search by title and artist",
            "search",
            {"track_name": title, "artist_name": track["artist"]},
        ),
        ("keyword search", "search", {"q": f"{title} {track['artist']}"}),
    )
    steps = [log.attempt("LRCLIB", method, _terms(params)) for method, _, params in queries]
    # every query runs, so the page can compare them; one failing shouldn't stop the others
    replies = await asyncio.gather(
        *(_lrclib_query(client, path, params, s) for (_, path, params), s in zip(queries, steps)),
        return_exceptions=True,
    )
    results = [r for reply in replies if isinstance(reply, list) for r in reply]
    data = _pick_best(results, track)

    for step, reply in zip(steps, replies):
        if isinstance(reply, BaseException):
            finish(step, "failed", str(reply))
        else:
            _report(step, reply, track, data)
    if data is None:
        if errors := [r for r in replies if isinstance(r, BaseException)]:
            raise errors[0]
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


def _pick_best(results: list[dict], track: Track) -> dict | None:
    """A title and artist match first, then timings, then the closest length; None if all too far off."""
    ok = [r for r in results if _has_lyrics(r) and abs(_diff(r, track)) <= MAX_DIFF_S]
    return min(
        ok,
        key=lambda r: (not _matches(r, track), not _timed(r), abs(_diff(r, track))),
        default=None,
    )


def _report(step: Step, results: list[dict], track: Track, best: dict | None) -> None:
    """Record a query's results for the page, and whether the pick came from them."""
    step["results"] = [_candidate(r, track, best) for r in results]
    if best and any(r.get("id") == best.get("id") for r in results):
        kind = "instrumental" if best.get("instrumental") else "synced" if _timed(best) else "plain"
        finish(step, "found", f"picked LRCLIB #{best.get('id')}, {kind}")
    else:
        finish(step, "missed", "none picked" if results else "no results")


def _candidate(r: dict, track: Track, best: dict | None) -> Candidate:
    return {
        "id": r.get("id"),
        "title": r.get("trackName") or "",
        "artist": r.get("artistName") or "",
        "album": r.get("albumName") or "",
        "diff": round(_diff(r, track), 1),
        "synced": bool(r.get("syncedLyrics")),
        "plain": bool(r.get("plainLyrics")),
        "instrumental": bool(r.get("instrumental")),
        "match": _matches(r, track),
        "chosen": best is not None and r.get("id") == best.get("id"),
    }


def _matches(r: dict, track: Track) -> bool:
    """Whether a result has the track's title and its artist as one of the result's artists."""
    title = _norm(_clean_title(r.get("trackName") or ""))
    if title != _norm(_clean_title(track["name"])):
        return False
    # whole names only: fan uploads credit "18 Queen" or "Queen - Topic"
    names = r.get("artistName") or ""
    artists = {_norm(names), *(_norm(a) for a in _ARTIST_SEP.split(names))}
    return _norm(track["artist"]) in artists


def _norm(s: str) -> str:
    """Lowercase words only, so punctuation and spacing don't block a match."""
    return " ".join(re.sub(r"[^\w]+", " ", s.lower()).split())


def _timed(r: dict) -> bool:
    return bool(r.get("syncedLyrics") or r.get("instrumental"))  # instrumentals need no timings


def _diff(r: dict, track: Track) -> float:
    """Seconds the result is longer (+) or shorter (-) than the Spotify track."""
    return (r.get("duration") or 0) - track["duration_ms"] / 1000


def _has_lyrics(d: dict | None) -> bool:
    return bool(d and (d.get("syncedLyrics") or d.get("plainLyrics") or d.get("instrumental")))


def _clean_title(title: str) -> str:
    """'Song - Remastered 2011' / 'Song (feat. X)' / 'Song (2011 Remaster)' -> 'Song'."""
    title = re.sub(r"\s+-\s+.*$", "", title)
    title = re.sub(r"\s*[\(\[](feat|ft|with|from)\.?\s[^\)\]]*[\)\]]", "", title, flags=re.I)
    title = re.sub(r"\s*[\(\[][^\)\]]*remaster[^\)\]]*[\)\]]", "", title, flags=re.I)
    return title.strip()


async def _lrclib_query(
    client: httpx.AsyncClient, path: str, params: dict[str, Any], step: Step
) -> list[dict]:
    """A query's results as a list; /get answers with one record, or 404 for none."""
    r = await _lrclib_get(client, path, params, step)
    if r.status_code != 200:
        return []
    data = r.json()
    return data if isinstance(data, list) else [data]


async def _lrclib_get(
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


def finish(step: Step, outcome: Literal["found", "missed", "failed"], detail: str) -> None:
    """Record how an attempt went."""
    step["outcome"], step["detail"] = outcome, detail


def _terms(params: dict[str, Any]) -> str:
    return " · ".join(f"{k}: {v}" for k, v in params.items())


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
