import asyncio

import httpx
import pytest

from lyrics_app import lyrics
from lyrics_app.lyrics import parse_lrc, parse_plain

REPO = "belambert/lrc-lyrics"


def mock_http(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_lookup_reports_each_step(monkeypatch):
    responses = {"get": [httpx.Response(503), httpx.Response(404)]}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "lrclib.net" and req.url.path.endswith("/get"):
            return responses["get"].pop(0)
        return httpx.Response(200, json=[]) if "search" in req.url.path else httpx.Response(404)

    async def no_sleep(_: float) -> None:
        pass

    client = mock_http(handler)
    monkeypatch.setattr(lyrics.asyncio, "sleep", no_sleep)
    track = {"name": "Song", "artist": "Artist", "album": "Album", "duration_ms": 180000}
    steps: list[str] = []

    assert asyncio.run(lyrics.fetch_lyrics(track, steps.append, repo=REPO, client=client)) is None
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


def _mock_http(github) -> tuple[httpx.AsyncClient, list[str]]:
    """Routes GitHub requests to `github` and LRCLIB /get to a hit; also returns the hosts hit."""
    hosts: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        hosts.append(req.url.host)
        if req.url.host == "raw.githubusercontent.com":
            assert req.url.path == "/belambert/lrc-lyrics/main/lyrics/abc123.lrc"
            return github(req)
        return httpx.Response(200, json=LRCLIB_HIT)

    return mock_http(handler), hosts


def test_repo_hit_skips_lrclib():
    lrc = "[id:abc123]\n[ti:Song]\n[00:02.00] from github"
    client, hosts = _mock_http(lambda _: httpx.Response(200, text=lrc))
    steps: list[str] = []

    result = asyncio.run(lyrics.fetch_lyrics(TRACK, steps.append, repo=REPO, client=client))
    assert result == {
        "synced": True,
        "instrumental": False,
        "lines": [{"t": 2000, "text": "from github"}],
        "source": "github",
    }
    assert hosts == ["raw.githubusercontent.com"]
    assert steps == ["Checking belambert/lrc-lyrics on GitHub"]


def test_repo_miss_falls_back_to_lrclib():
    client, hosts = _mock_http(lambda _: httpx.Response(404))

    result = asyncio.run(lyrics.fetch_lyrics(TRACK, repo=REPO, client=client))
    assert result and result["lines"] == [{"t": 1000, "text": "from lrclib"}]
    assert hosts == ["raw.githubusercontent.com", "lrclib.net"]


def test_repo_error_falls_back_to_lrclib():
    def fail(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=req)

    client, _ = _mock_http(fail)
    steps: list[str] = []

    result = asyncio.run(lyrics.fetch_lyrics(TRACK, steps.append, repo=REPO, client=client))
    assert result and result["source_id"] == 7
    assert steps[1] == "GitHub unreachable (ConnectError), skipping"


def test_repo_skipped_for_non_spotify_ids():
    client, hosts = _mock_http(lambda _: httpx.Response(500))

    asyncio.run(lyrics.fetch_lyrics({**TRACK, "id": "mock:track:1"}, repo=REPO, client=client))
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

    client = mock_http(handler)
    monkeypatch.setattr(lyrics.asyncio, "sleep", no_sleep)
    track = {"name": "Song", "artist": "Artist", "album": "Album", "duration_ms": 180000}
    with pytest.raises(RuntimeError, match="LRCLIB unavailable"):
        asyncio.run(lyrics.fetch_lyrics(track, repo=REPO, client=client))
