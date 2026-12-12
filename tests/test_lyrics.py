import asyncio

import httpx
import pytest

from lyrics_app import lyrics
from lyrics_app.lyrics import parse_lrc, parse_plain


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
    log = lyrics.Log()

    assert asyncio.run(lyrics.fetch_lyrics(track, log, client=client)) is None
    assert [(s["method"], s["outcome"], s["detail"], s["results"]) for s in log.steps] == [
        ("exact match", "missed", "no results", []),
        ("search by title and artist", "missed", "no results", []),
        ("keyword search", "missed", "no results", []),
    ]
    assert log.steps[0]["query"] == (
        "track_name: Song · artist_name: Artist · album_name: Album · duration: 180"
    )
    assert log.steps[2]["query"] == "q: Song Artist"


TRACK = {
    "id": "spotify:track:abc123",
    "name": "Song",
    "artist": "Artist",
    "album": "Album",
    "duration_ms": 180000,
}


def custom(track, handler) -> tuple[dict | None, list]:
    log = lyrics.Log()
    result = asyncio.run(lyrics.fetch_custom(track, log, client=mock_http(handler)))
    return result, [(s["query"], s["outcome"], s["detail"]) for s in log.steps]


def test_custom_tries_the_isrc_then_each_track_id():
    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url).startswith(
            "https://raw.githubusercontent.com/belambert/lrc-lyrics/main/lyrics/"
        )
        if req.url.path.endswith("/abc123.lrc"):
            return httpx.Response(200, text="[ti:Song]\n[00:02.00] hi")
        return httpx.Response(404)

    track = {**TRACK, "isrc": "FR9W12242378", "linked_id": "spotify:track:asked"}
    result, steps = custom(track, handler)
    assert result == {"synced": True, "instrumental": False, "lines": [{"t": 2000, "text": "hi"}]}
    assert steps == [
        ("lyrics/isrc/FR9W12242378.lrc", "missed", "no such file"),
        ("lyrics/spotify/asked.lrc", "missed", "no such file"),
        ("lyrics/spotify/abc123.lrc", "found", "synced"),
    ]


def test_custom_stops_at_an_isrc_match():
    _, steps = custom(
        {**TRACK, "isrc": "FR9W12242378"}, lambda _: httpx.Response(200, text="[00:02.00] hi")
    )
    assert steps == [("lyrics/isrc/FR9W12242378.lrc", "found", "synced")]


def test_custom_failures_are_reported_not_raised():
    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=req)

    path = "lyrics/spotify/abc123.lrc"
    assert custom(TRACK, down) == (None, [(path, "failed", "unreachable (ConnectError)")])
    assert custom(TRACK, lambda _: httpx.Response(500)) == (None, [(path, "failed", "HTTP 500")])
    untimed = custom(TRACK, lambda _: httpx.Response(200, text="hi"))
    assert untimed == (None, [(path, "missed", "no timed lines in the file")])


def test_custom_skips_non_spotify_ids():
    assert custom({**TRACK, "id": "mock:track:1"}, lambda _: pytest.fail("queried")) == (None, [])


def hit(id: int, title="Song", artist="Artist", synced=True, duration=180.0) -> dict:
    lrc = {"syncedLyrics": "[00:01.00] hi"} if synced else {"plainLyrics": "hi"}
    return {"id": id, "trackName": title, "artistName": artist, "duration": duration, **lrc}


@pytest.mark.parametrize(
    "results, best",
    [
        ([hit(1, title="Other", duration=180), hit(2, duration=184)], 2),  # match beats length
        ([hit(1, synced=False), hit(2, duration=183)], 2),  # timings beat length
        ([hit(1, duration=183), hit(2, duration=179.5)], 2),  # then the closest length
        ([hit(1, title="Other"), hit(2, synced=False)], 2),  # match beats timings
        ([hit(1, duration=200)], None),  # too far off to be the same recording
    ],
)
def test_pick_best_ranks_match_then_timings_then_length(results, best):
    picked = lyrics._pick_best(results, TRACK)
    assert (picked and picked["id"]) == best


@pytest.mark.parametrize(
    "title, artist, match",
    [
        ("song!", "ARTIST", True),
        ("Song (feat. Guest)", "Guest & Artist", True),
        ("Song - Live", "Artist", True),
        ("Song (Remastered 2011)", "Artist", True),
        ("Song", "Other, Artist", True),
        ("Song", "Other feat. Artist", True),
        ("Song Remix", "Artist", False),
        ("Song", "Artistry", False),
        ("Song", "18 Artist", False),  # fan uploads
        ("Song", "Artist - Topic", False),
    ],
)
def test_matches_ignores_case_punctuation_and_versions(title, artist, match):
    assert lyrics._matches({"trackName": title, "artistName": artist}, TRACK) is match


def lrclib(get, search) -> httpx.AsyncClient:
    """LRCLIB answering /get with `get` and both searches with `search`."""
    return mock_http(lambda req: get if req.url.path.endswith("/get") else search)


def test_every_query_runs_and_reports_its_results():
    exact = hit(1, synced=False)
    search = httpx.Response(200, json=[hit(1, synced=False), hit(2, duration=181.24), hit(3, "X")])
    log = lyrics.Log()

    result = asyncio.run(
        lyrics.fetch_lyrics(TRACK, log, client=lrclib(httpx.Response(200, json=exact), search))
    )
    assert result and result["source_id"] == 2 and result["synced"]
    assert [(s["outcome"], s["detail"]) for s in log.steps] == [
        ("missed", "none picked"),
        ("found", "picked LRCLIB #2, synced"),
        ("found", "picked LRCLIB #2, synced"),
    ]
    _, by_title, _ = log.steps
    assert [
        (c["id"], c["diff"], c["synced"], c["match"], c["chosen"]) for c in by_title["results"]
    ] == [
        (1, 0.0, False, True, False),
        (2, 1.24, True, True, True),
        (3, 0.0, True, False, False),
    ]


def test_a_failed_query_doesnt_block_the_others(monkeypatch):
    async def no_sleep(_: float) -> None:
        pass

    monkeypatch.setattr(lyrics.asyncio, "sleep", no_sleep)
    log = lyrics.Log()
    client = lrclib(httpx.Response(503), httpx.Response(200, json=[hit(2)]))

    result = asyncio.run(lyrics.fetch_lyrics(TRACK, log, client=client))
    assert result and result["source_id"] == 2
    assert [s["outcome"] for s in log.steps] == ["failed", "found", "found"]


def test_lrclib_down_raises_rather_than_not_found(monkeypatch):
    async def no_sleep(_: float) -> None:
        pass

    monkeypatch.setattr(lyrics.asyncio, "sleep", no_sleep)
    client = lrclib(httpx.Response(503), httpx.Response(503))

    with pytest.raises(RuntimeError, match="LRCLIB unavailable"):
        asyncio.run(lyrics.fetch_lyrics(TRACK, client=client))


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
