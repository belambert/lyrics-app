import time

import pytest
from fastapi.testclient import TestClient

from lyrics_app import server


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
    monkeypatch.setattr(server, "PASSWORD", "hunter2")
    assert client.get("/").status_code == 401
    assert client.get("/", auth=("any", "wrong")).status_code == 401
    assert client.get("/", headers={"Authorization": "Basic %%%"}).status_code == 401
    assert client.get("/", auth=("any", "hunter2")).status_code == 200
