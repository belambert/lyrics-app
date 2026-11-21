import asyncio

import httpx
import pytest

from lyrics_app import lyrics
from lyrics_app.lyrics import parse_lrc, parse_plain

REPO = "belambert/lrc-lyrics"


def test_lookup_reports_each_step(monkeypatch):
    responses = {"get": [httpx.Response(503), httpx.Response(404)]}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "lrclib.net" and req.url.path.endswith("/get"):
            return responses["get"].pop(0)
        return httpx.Response(200, json=[]) if "search" in req.url.path else httpx.Response(404)

    async def no_sleep(_: float) -> None:
        pass

    real = httpx.AsyncClient
    monkeypatch.setattr(
        lyrics.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    monkeypatch.setattr(lyrics.asyncio, "sleep", no_sleep)
    track = {"name": "Song", "artist": "Artist", "album": "Album", "duration_ms": 180000}
    steps: list[str] = []

    assert asyncio.run(lyrics.fetch_lyrics(track, steps.append, repo=REPO)) is None
    assert steps == [
        "Looking for an exact match on LRCLIB",
        "LRCLIB is busy (HTTP 503), retrying in 2s",
        "Searching LRCLIB by title and artist",
        "Searching LRCLIB by keywords",
    ]


TRACK = {
    "id": "spotify:track:abc123",
    "name": "Song",
    "artist": "Artist",
    "album": "Album",
    "duration_ms": 180000,
}
LRCLIB_HIT = {"id": 7, "syncedLyrics": "[00:01.00] from lrclib", "duration": 180}


def _mock_http(monkeypatch, github) -> list[str]:
    """Routes GitHub requests to `github` and LRCLIB /get to a hit; returns the hosts hit."""
    hosts: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        hosts.append(req.url.host)
        if req.url.host == "raw.githubusercontent.com":
            assert req.url.path == "/belambert/lrc-lyrics/main/lyrics/abc123.lrc"
            return github(req)
        return httpx.Response(200, json=LRCLIB_HIT)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        lyrics.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    return hosts


def test_repo_hit_skips_lrclib(monkeypatch):
    lrc = "[id:abc123]\n[ti:Song]\n[00:02.00] from github"
    hosts = _mock_http(monkeypatch, lambda _: httpx.Response(200, text=lrc))
    steps: list[str] = []

    result = asyncio.run(lyrics.fetch_lyrics(TRACK, steps.append, repo=REPO))
    assert result == {
        "synced": True,
        "instrumental": False,
        "lines": [{"t": 2000, "text": "from github"}],
        "source": "github",
    }
    assert hosts == ["raw.githubusercontent.com"]
    assert steps == ["Checking belambert/lrc-lyrics on GitHub"]


def test_repo_miss_falls_back_to_lrclib(monkeypatch):
    hosts = _mock_http(monkeypatch, lambda _: httpx.Response(404))

    result = asyncio.run(lyrics.fetch_lyrics(TRACK, repo=REPO))
    assert result and result["lines"] == [{"t": 1000, "text": "from lrclib"}]
    assert hosts == ["raw.githubusercontent.com", "lrclib.net"]


def test_repo_error_falls_back_to_lrclib(monkeypatch):
    def fail(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=req)

    _mock_http(monkeypatch, fail)
    steps: list[str] = []

    result = asyncio.run(lyrics.fetch_lyrics(TRACK, steps.append, repo=REPO))
    assert result and result["source_id"] == 7
    assert steps[1] == "GitHub unreachable (ConnectError), skipping"


def test_repo_skipped_for_non_spotify_ids(monkeypatch):
    hosts = _mock_http(monkeypatch, lambda _: httpx.Response(500))

    asyncio.run(lyrics.fetch_lyrics({**TRACK, "id": "mock:track:1"}, repo=REPO))
    assert hosts == ["lrclib.net"]


def test_parse_lrc_sorts_and_skips_metadata():
    lines = parse_lrc("[ar:Someone]\n[00:05.00] second\n[00:01.50] first\njunk")
    assert lines == [{"t": 1500, "text": "first"}, {"t": 5000, "text": "second"}]


def test_parse_lrc_repeats_lines_with_several_timestamps():
    assert [l["t"] for l in parse_lrc("[00:01.00][00:10.00] chorus")] == [1000, 10000]


def test_parse_lrc_applies_offset():
    lines = parse_lrc("[offset:500]\n[00:02.00] hi\n[00:00.20] early")
    assert [l["t"] for l in lines] == [0, 1500]


def test_parse_plain_keeps_blank_lines():
    assert parse_plain("one\n\n two ") == [
        {"t": None, "text": "one"},
        {"t": None, "text": ""},
        {"t": None, "text": "two"},
    ]


def test_lrclib_outage_raises(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503) if req.url.host == "lrclib.net" else httpx.Response(404)

    async def no_sleep(_: float) -> None:
        pass

    real = httpx.AsyncClient
    monkeypatch.setattr(
        lyrics.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    monkeypatch.setattr(lyrics.asyncio, "sleep", no_sleep)
    track = {"name": "Song", "artist": "Artist", "album": "Album", "duration_ms": 180000}
    with pytest.raises(RuntimeError, match="LRCLIB unavailable"):
        asyncio.run(lyrics.fetch_lyrics(track, repo=REPO))
