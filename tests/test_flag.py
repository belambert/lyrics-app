from urllib.parse import parse_qs, urlsplit

from lyrics_app import flag

TRACK = {
    "id": "spotify:track:abc",
    "name": "Song",
    "artist": "Artist",
    "album": "Album",
    "duration_ms": 183_250,
    "artwork_url": None,
}


def result(id: int, match=True, synced=True, diff=0.0, chosen=False) -> dict:
    return {
        "id": id,
        "title": "Song",
        "artist": "Artist",
        "album": "",
        "diff": diff,
        "synced": synced,
        "plain": not synced,
        "instrumental": False,
        "match": match,
        "chosen": chosen,
    }


def entry() -> dict:
    step = {
        "t": 0.0,
        "source": "LRCLIB",
        "method": "keyword search",
        "query": "q: Song Artist",
        "outcome": "found",
        "detail": "picked LRCLIB #2, synced",
        "results": [result(1, match=False), result(2, diff=-0.25, chosen=True), result(3, diff=3)]
        + [result(i, synced=False) for i in range(4, 9)],
    }
    lyrics = {
        "status": "ready",
        "synced": True,
        "instrumental": False,
        "lines": [{"t": 1000, "text": "first"}, {"t": 64500, "text": "second"}],
        "source_id": 2,
        "steps": [step],
    }
    translation = {"status": "error", "error": "ValueError: bad reply"}
    return {"track": TRACK, "lyrics": lyrics, "translation": translation}


PAGE = flag.PageState(65_000, -300, 1, True, False, "TestBrowser/1.0")


def test_report_has_the_debugging_details():
    body = flag.report(entry(), PAGE, "https://lyrics.example")
    assert body.startswith("What's wrong:\n")
    for want in [
        "Track: Song — Artist (Album), 3:03.250",
        "Lyrics: synced, 2 lines",
        "LRCLIB: https://lrclib.net/tracks/2",
        "Playing at: 1:05.000, timing offset −0.300s",
        "Highlighted: line 2 of 2 at 1:04.500: second",
        "Translation: error (ValueError: bad reply)",
        "Shown: translation on, romanization off",
        "Browser: TestBrowser/1.0",
        "✓ LRCLIB · keyword search — picked LRCLIB #2, synced",
        "8 results, 3 synced, 7 match",
    ]:
        assert want in body, want


def test_report_lists_only_the_top_results_ranked():
    body = flag.report(entry(), PAGE, "")
    listed = [l.split()[0] for l in body.splitlines() if l.strip().startswith("#")]
    assert listed == ["#2", "#3", "#4"]  # matched and synced first, then by length
    assert "#2 Song — Artist · synced · match · −0.250s  ← picked" in body


def test_mailto_addresses_and_encodes_the_email():
    link = flag.mailto("me@example.com", entry(), PAGE, "")
    parts = urlsplit(link)
    assert parts.scheme == "mailto" and parts.path == "me@example.com"
    q = parse_qs(parts.query)
    assert q["subject"] == ["Lyrics flag: Song — Artist"]
    assert q["body"] == [flag.report(entry(), PAGE, "")]
