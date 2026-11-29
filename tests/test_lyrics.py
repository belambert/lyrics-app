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
    log = lyrics.Log()

    assert asyncio.run(lyrics.fetch_lyrics(track, log, repo=REPO, client=client)) is None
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
    log = lyrics.Log()

    result = asyncio.run(lyrics.fetch_lyrics(TRACK, log, repo=REPO, client=client))
    assert result == {
        "synced": True,
        "instrumental": False,
        "lines": [{"t": 2000, "text": "from github"}],
        "source": "github",
    }
    assert hosts == ["raw.githubusercontent.com"]
    [step] = log.steps
    assert step["source"] == "GitHub" and step["query"] == "lyrics/abc123.lrc"
    assert step["outcome"] == "found" and step["detail"] == "1 timed lines"


def test_repo_miss_falls_back_to_lrclib():
    client, hosts = _mock_http(lambda _: httpx.Response(404))

    result = asyncio.run(lyrics.fetch_lyrics(TRACK, repo=REPO, client=client))
    assert result and result["lines"] == [{"t": 1000, "text": "from lrclib"}]
    assert hosts == ["raw.githubusercontent.com"] + ["lrclib.net"] * 3


def test_repo_tries_the_release_that_was_asked_for_first():
    paths: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        paths.append(req.url.path)
        found = req.url.path.endswith("/played.lrc")
        return httpx.Response(200, text="[00:01.00] hi") if found else httpx.Response(404)

    track = {**TRACK, "id": "spotify:track:played", "linked_id": "spotify:track:asked"}
    log = lyrics.Log()
    result = asyncio.run(lyrics.fetch_custom(track, log, repo=REPO, client=mock_http(handler)))

    assert result and result["source"] == "github"
    assert [s["query"] for s in log.steps] == ["lyrics/asked.lrc", "lyrics/played.lrc"]


def test_repo_error_falls_back_to_lrclib():
    def fail(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=req)

    client, _ = _mock_http(fail)
    log = lyrics.Log()

    result = asyncio.run(lyrics.fetch_lyrics(TRACK, log, repo=REPO, client=client))
    assert result and result["source_id"] == 7
    github, exact, *_ = log.steps
    assert (github["outcome"], github["detail"]) == ("failed", "unreachable (ConnectError)")
    assert (exact["outcome"], exact["detail"]) == ("found", "picked LRCLIB #7, synced")


def test_repo_skipped_for_non_spotify_ids():
    client, hosts = _mock_http(lambda _: httpx.Response(500))

    asyncio.run(lyrics.fetch_lyrics({**TRACK, "id": "mock:track:1"}, repo=REPO, client=client))
    assert set(hosts) == {"lrclib.net"}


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
        lyrics._fetch_lrclib(TRACK, log, lrclib(httpx.Response(200, json=exact), search))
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

    result = asyncio.run(lyrics._fetch_lrclib(TRACK, log, client))
    assert result and result["source_id"] == 2
    assert [s["outcome"] for s in log.steps] == ["failed", "found", "found"]


def test_lrclib_down_raises_rather_than_not_found(monkeypatch):
    async def no_sleep(_: float) -> None:
        pass

    monkeypatch.setattr(lyrics.asyncio, "sleep", no_sleep)
    client = lrclib(httpx.Response(503), httpx.Response(503))

    with pytest.raises(RuntimeError, match="LRCLIB unavailable"):
        asyncio.run(lyrics._fetch_lrclib(TRACK, lyrics.Log(), client))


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
