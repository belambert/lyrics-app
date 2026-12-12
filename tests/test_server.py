import json
import time
from dataclasses import replace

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


def test_config_tells_the_page_whether_to_debug(client, monkeypatch):
    assert client.get("/api/config").json()["debug"] is False
    use(monkeypatch, debug=True)
    assert client.get("/api/config").json()["debug"] is True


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


def test_flag_is_off_until_set_up(client):
    assert client.get("/api/config").json()["can_flag"] is False
    assert client.post("/api/flag", json={"id": "mock:track:1"}).status_code == 404


def test_flag_sends_the_report(client, monkeypatch):
    use(monkeypatch, flag_email="me@example.com", resend_api_key="re_test")
    sent = []

    async def send(s, http, tl, page):
        sent.append((tl["track"]["id"], page))

    monkeypatch.setattr(server.flag, "send", send)
    assert client.get("/api/config").json()["can_flag"] is True
    client.get("/api/now")

    body = {"id": "mock:track:1", "position_ms": 5000, "line": 0, "romanization": False}
    r = client.post("/api/flag", json=body, headers={"User-Agent": "Tester"})
    assert r.json() == {"ok": True}
    [(tid, page)] = sent
    assert tid == "mock:track:1" and page.position_ms == 5000 and page.line == 0
    assert page.user_agent == "Tester" and not page.romanization
    assert client.post("/api/flag", json={"id": "nope"}).status_code == 404


def test_flag_reports_a_failed_send(client, monkeypatch):
    use(monkeypatch, flag_email="me@example.com", resend_api_key="re_test")

    async def send(s, http, tl, page):
        raise RuntimeError("Resend: bad key")

    monkeypatch.setattr(server.flag, "send", send)
    client.get("/api/now")
    r = client.post("/api/flag", json={"id": "mock:track:1"})
    assert r.status_code == 502 and "Resend: bad key" in r.json()["detail"]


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


def test_refetch_starts_a_fresh_lookup(client):
    client.get("/api/now")
    params = {"id": "mock:track:1"}
    deadline = time.time() + 5
    while client.get("/api/lyrics", params=params).json()["lyrics"]["status"] != "ready":
        assert time.time() < deadline
        time.sleep(0.1)

    assert client.post("/api/lyrics/refresh", params=params).json()["ok"]
    assert client.get("/api/lyrics", params=params).json()["lyrics"]["status"] == "loading"


def events(client, id, **kw):
    """The entries a lyrics event stream sends, until the server ends it."""
    with client.stream("GET", "/api/lyrics/events", params={"id": id}, **kw) as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        return [json.loads(l[5:]) for l in r.iter_lines() if l.startswith("data:")]


def test_lyrics_events_stream_changes_until_done(client):
    client.get("/api/now")
    sent = events(client, "mock:track:1")
    assert sent[0]["lyrics"]["status"] == "loading" and not sent[0]["done"]
    assert sent[-1]["done"] and sent[-1]["translation"]["status"] == "ready"
    assert not any(e["done"] for e in sent[:-1])
    assert len({json.dumps(e) for e in sent}) == len(sent)  # only changes are sent

    # already done: one event, then the stream ends
    assert [e["done"] for e in events(client, "mock:track:1")] == [True]


def test_lyrics_events_unknown_track_is_404(client):
    assert client.get("/api/lyrics/events", params={"id": "nope"}).status_code == 404


def test_lyrics_events_need_the_password(client, monkeypatch):
    client.get("/api/now")
    use(monkeypatch, password="hunter2")
    assert client.get("/api/lyrics/events", params={"id": "mock:track:1"}).status_code == 401
    assert events(client, "mock:track:1", auth=("any", "hunter2"))[-1]["done"]


@pytest.mark.parametrize("name, value", [("EVENTS_MAX_S", 0), ("stopping", True)])
def test_lyrics_events_end_on_time_limit_or_shutdown(client, monkeypatch, name, value):
    client.get("/api/now")
    client.post("/api/lyrics/refresh", params={"id": "mock:track:1"})
    monkeypatch.setattr(server, name, value)
    assert events(client, "mock:track:1") == []


def test_services_share_one_http_client(client):
    assert server.pipeline.client is spotify_api._http_client
    assert server.pipeline.client.headers["User-Agent"].startswith("lyrics-app/")
