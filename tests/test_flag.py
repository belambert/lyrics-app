import asyncio
import json

import httpx
import pytest

from lyrics_app import flag
from lyrics_app.config import Settings

TRACK = {
    "id": "spotify:track:abc",
    "name": "Song",
    "artist": "Artist",
    "album": "Album",
    "duration_ms": 183_250,
    "artwork_url": None,
}
SETTINGS = Settings(flag_email="me@example.com", resend_api_key="re_test")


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
        + [result(i, synced=False) for i in range(4, 6)],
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
    for want in [
        "Track: Song — Artist (Album), 3:03.250",
        "Lyrics: synced, 2 lines",
        "LRCLIB: https://lrclib.net/tracks/2",
        "Playing at: 1:05.000, timing offset −0.300s",
        "Highlighted: line 2 of 2 at 1:04.500: second",
        "Translation: error (ValueError: bad reply)",
        "Shown: translation on, romanization off",
        "Browser: TestBrowser/1.0",
        "Server: https://lyrics.example",
        "✓ LRCLIB · keyword search — picked LRCLIB #2, synced",
        "5 results, 3 synced, 4 match",
    ]:
        assert want in body, want


def test_report_lists_every_result_ranked():
    body = flag.report(entry(), PAGE, "")
    listed = [l.split()[0] for l in body.splitlines() if l.strip().startswith("#")]
    assert listed == ["#2", "#3", "#4", "#5", "#1"]  # match, then timings, then length
    assert "#2 Song — Artist · synced · match · −0.250s  ← picked" in body


def resend(response: httpx.Response, sent: list[httpx.Request]) -> httpx.AsyncClient:
    def handler(req: httpx.Request) -> httpx.Response:
        sent.append(req)
        return response

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_send_posts_the_report_to_resend():
    sent: list[httpx.Request] = []
    client = resend(httpx.Response(200, json={"id": "e1"}), sent)

    asyncio.run(flag.send(SETTINGS, client, entry(), PAGE))
    [req] = sent
    assert str(req.url) == flag.RESEND_URL
    assert req.headers["Authorization"] == "Bearer re_test"
    email = json.loads(req.content)
    assert email["to"] == ["me@example.com"] and email["from"] == SETTINGS.flag_from
    assert email["subject"] == "Lyrics flag: Song — Artist"
    assert email["text"] == flag.report(entry(), PAGE, SETTINGS.base_url)


def test_send_raises_when_resend_refuses():
    client = resend(httpx.Response(403, json={"message": "domain not verified"}), [])
    with pytest.raises(RuntimeError, match="Resend: domain not verified"):
        asyncio.run(flag.send(SETTINGS, client, entry(), PAGE))
