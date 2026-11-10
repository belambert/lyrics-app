import asyncio

import httpx

from lyrics_app import lyrics
from lyrics_app.lyrics import parse_lrc, parse_plain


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

    assert asyncio.run(lyrics.fetch_lyrics(track, steps.append)) is None
    assert steps == [
        "Looking for an exact match on LRCLIB",
        "LRCLIB is busy (HTTP 503), retrying in 2s",
        "Searching LRCLIB by title and artist",
        "Searching LRCLIB by keywords",
        "Trying lyrics.ovh (plain lyrics only)",
    ]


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
