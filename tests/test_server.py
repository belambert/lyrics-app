import asyncio
import time
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from lyrics_app import server, spotify_api


def use(monkeypatch, **changes):
    """Override some of the server's settings for one test."""
    monkeypatch.setattr(server, "settings", replace(server.settings, **changes))


@pytest.fixture
def client():
    with TestClient(server.app) as c:
        yield c


def test_now_reports_the_playing_track(client):
    info = client.get("/api/now").json()
    assert info["state"] == "playing"
    assert info["track"]["id"] == "mock:track:1"
    assert "server_time" in info


def test_lyrics_load_for_the_playing_track(client):
    client.get("/api/now")
    deadline = time.time() + 5
    while not (entry := client.get("/api/lyrics", params={"id": "mock:track:1"}).json())["done"]:
        assert time.time() < deadline, entry
        time.sleep(0.1)
    assert entry["lyrics"]["status"] == "ready"
    assert entry["translation"]["status"] == "ready"


def test_unknown_track_is_404(client):
    assert client.get("/api/lyrics", params={"id": "nope"}).status_code == 404


def test_password(client, monkeypatch):
    use(monkeypatch, password="hunter2")
    assert client.get("/").status_code == 401
    assert client.get("/", auth=("any", "wrong")).status_code == 401
    assert client.get("/", headers={"Authorization": "Basic %%%"}).status_code == 401
    assert client.get("/", auth=("any", "hunter2")).status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
    ],
)
def test_cross_site_posts_are_refused(client, headers):
    assert client.post("/api/seek", json={"position_ms": 0}, headers=headers).status_code == 403
    assert client.get("/api/now", headers=headers).status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"},
        {"Sec-Fetch-Site": "none"},
        {"Origin": "http://testserver"},
        {"Origin": "https://lyrics.fly.dev", "Host": "lyrics.fly.dev"},
        {"Origin": "http://192.168.1.5:5972", "Host": "192.168.1.5:5972"},
    ],
)
def test_same_origin_posts_are_allowed(client, headers):
    assert client.post("/api/seek", json={"position_ms": 0}, headers=headers).status_code == 200


def test_ui_files_are_revalidated(client):
    assert client.get("/").headers["cache-control"] == "no-cache"
    r = client.get("/static/app.js")
    assert r.headers["cache-control"] == "no-cache"
    again = client.get("/static/app.js", headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304


def test_shuffling_reads_spotify_player_state(monkeypatch):
    async def fake_call(method, path, **params):
        return httpx.Response(200, json={"shuffle_state": False, "smart_shuffle": True})

    monkeypatch.setattr(spotify_api, "_call", fake_call)
    assert asyncio.run(spotify_api.shuffling())


def test_pasted_lyrics_replace_the_lookup_until_refetched(client):
    client.get("/api/now")
    params = {"id": "mock:track:1"}
    assert client.post("/api/lyrics/custom", params=params, json={"text": "uno\ndos"}).json()["ok"]
    lyrics = client.get("/api/lyrics", params=params).json()["lyrics"]
    assert lyrics["source"] == "manual" and not lyrics["synced"]

    client.post("/api/lyrics/refresh", params=params)
    assert client.get("/api/lyrics", params=params).json()["lyrics"]["status"] == "loading"


def test_services_share_one_http_client(client):
    assert server.pipeline.client is spotify_api._http_client
    assert server.pipeline.client.headers["User-Agent"].startswith("lyrics-app/")
