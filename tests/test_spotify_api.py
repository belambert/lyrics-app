import asyncio
import time

import httpx

from lyrics_app import spotify_api


def test_concurrent_callers_refresh_once(monkeypatch):
    refreshes = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal refreshes
        refreshes += 1
        await asyncio.sleep(0.01)  # let the other caller reach the lock
        return httpx.Response(200, json={"access_token": "new", "expires_in": 3600})

    monkeypatch.setattr(spotify_api, "_token_path", None)
    monkeypatch.setattr(
        spotify_api,
        "_token",
        {"access_token": "old", "refresh_token": "r", "expires_at": time.time()},
    )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            spotify_api.use_http_client(client)
            return await asyncio.gather(spotify_api._access_token(), spotify_api._access_token())

    assert asyncio.run(run()) == ["new", "new"]
    assert refreshes == 1


def test_track_keeps_the_isrc_and_the_requested_id():
    item = {
        "uri": "spotify:track:played",
        "name": "Song",
        "artists": [{"name": "A"}],
        "album": {"name": "B", "images": []},
        "duration_ms": 1,
        "external_ids": {"isrc": "frz035901140"},
        "linked_from": {"uri": "spotify:track:asked"},
    }
    t = spotify_api._track(item)
    assert t["id"] == "spotify:track:played" and t["linked_id"] == "spotify:track:asked"
    assert t["isrc"] == "FRZ035901140"
