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


def test_lookup_steps_are_visible_while_running(monkeypatch):
    seen = []

    async def fetch(track, note, repo):
        note("Checking")
        seen.extend(server.entries["steps"]["lyrics"]["steps"])

    use(monkeypatch, mock=False)
    monkeypatch.setattr(server, "fetch_lyrics", fetch)
    entry = {"track": {}, "lyrics": {"status": "loading"}, "translation": {"status": "pending"}}
    monkeypatch.setitem(server.entries, "steps", entry)

    asyncio.run(server._process("steps"))

    assert len(seen) == 1 and seen[0].endswith("s  Checking")
    assert entry["lyrics"] == {"status": "not_found"}


def test_translation_failure_exposes_debug_info(monkeypatch):
    async def fail(lines, title, artist, s, attempts):
        attempts.append({"problem": "Bad JSON", "response": "nope", "seconds": 1.5})
        raise ValueError("unusable")

    use(monkeypatch, mock=False)
    monkeypatch.setattr(server.translate, "available", lambda _: True)
    monkeypatch.setattr(server.translate, "translate_lines", fail)
    track = {"name": "Song", "artist": "Artist"}
    lyrics = {"status": "ready", "lines": [{"text": "hola"}, {"text": " "}]}
    monkeypatch.setitem(server.entries, "dbg", {"track": track, "lyrics": lyrics})

    asyncio.run(server._translate("dbg"))

    t = server.entries["dbg"]["translation"]
    assert t["status"] == "error" and t["error"] == "ValueError: unusable"
    assert t["debug"]["lines"] == 1
    assert t["debug"]["attempts"][0]["response"] == "nope"


def test_unknown_track_is_404(client):
    assert client.get("/api/lyrics", params={"id": "nope"}).status_code == 404


def test_password(client, monkeypatch):
    use(monkeypatch, password="hunter2")
    assert client.get("/").status_code == 401
    assert client.get("/", auth=("any", "wrong")).status_code == 401
    assert client.get("/", headers={"Authorization": "Basic %%%"}).status_code == 401
    assert client.get("/", auth=("any", "hunter2")).status_code == 200


def test_ui_files_are_revalidated(client):
    assert client.get("/").headers["cache-control"] == "no-cache"
    r = client.get("/static/app.js")
    assert r.headers["cache-control"] == "no-cache"
    again = client.get("/static/app.js", headers={"If-None-Match": r.headers["etag"]})
    assert again.status_code == 304


def test_shuffle_prefetch_translates_only_once_the_song_plays():
    async def go():
        tid = "mock:track:shuffled"
        server.seen_tracks[tid] = {"id": tid, "name": "Guess", "artist": "Queue"}
        server.deferred.add(tid)
        server._get_entry(tid)
        await server.jobs[tid]
        assert server.entries[tid]["lyrics"]["status"] == "ready"
        assert server.entries[tid]["translation"]["status"] == "deferred"

        server._undefer(tid)
        await server.jobs[tid]
        assert server.entries[tid]["translation"]["status"] == "ready"
        assert tid not in server.deferred

    asyncio.run(go())


def test_shuffling_reads_spotify_player_state(monkeypatch):
    async def fake_call(method, path, **params):
        return httpx.Response(200, json={"shuffle_state": False, "smart_shuffle": True})

    monkeypatch.setattr(spotify_api, "_call", fake_call)
    assert asyncio.run(spotify_api.shuffling())


def test_cached_plain_lyrics_pick_up_a_new_repo_file(monkeypatch):
    async def fetch_repo(track, note, repo):
        return {"synced": True, "instrumental": False, "lines": [{"t": 0, "text": "hi"}]}

    use(monkeypatch, mock=False)
    monkeypatch.setattr(server, "fetch_repo", fetch_repo)
    monkeypatch.setattr(server.translate, "available", lambda _: False)
    tid = "spotify:track:plain"
    lyrics = {"status": "ready", "synced": False, "lines": [{"t": None, "text": "hi"}]}
    entry = {"track": {"id": tid}, "lyrics": lyrics, "translation": {"status": "skipped"}}
    monkeypatch.setitem(server.entries, tid, entry)

    async def go():
        assert not (await server.get_lyrics(tid))["done"]  # still checking
        await server.jobs[tid]
        return await server.get_lyrics(tid)

    e = asyncio.run(go())
    assert e["done"] and e["lyrics"]["synced"]
    assert e["translation"]["status"] == "disabled"


def test_repo_recheck_is_throttled_and_skips_pasted_lyrics(monkeypatch):
    plain = {"track": {}, "lyrics": {"status": "ready", "synced": False}}
    manual = {"track": {}, "lyrics": {"status": "ready", "synced": False, "source": "manual"}}
    synced = {"track": {}, "lyrics": {"status": "ready", "synced": True}}
    missing = {"track": {}, "lyrics": {"status": "not_found"}}
    monkeypatch.setattr(server, "repo_checked", {"recent": time.time()})

    assert server._repo_check_due("a", plain) and server._repo_check_due("b", missing)
    assert not server._repo_check_due("recent", plain)
    assert not server._repo_check_due("c", manual) and not server._repo_check_due("d", synced)


def test_refetch_during_a_translation_starts_a_fresh_lookup(monkeypatch):
    async def fetch(track, note, repo):
        return {"synced": True, "instrumental": False, "lines": [{"t": 0, "text": "hola"}]}

    async def slow(texts, title, artist, s, attempts):
        await asyncio.sleep(10)

    use(monkeypatch, mock=False)
    monkeypatch.setattr(server, "fetch_lyrics", fetch)
    monkeypatch.setattr(server.translate, "available", lambda _: True)
    monkeypatch.setattr(server.translate, "translate_lines", slow)
    tid = "mock:track:busy"
    monkeypatch.setitem(server.seen_tracks, tid, {"id": tid, "name": "Song", "artist": "A"})

    async def go():
        server._get_entry(tid)
        while server.entries[tid]["translation"]["status"] != "loading":
            await asyncio.sleep(0.05)
        await server.refresh(tid)
        server._get_entry(tid)
        while server.entries[tid]["lyrics"]["status"] == "loading":
            await asyncio.sleep(0.05)
        server.jobs.pop(tid).cancel()

    asyncio.run(asyncio.wait_for(go(), 5))
    assert server.entries[tid]["lyrics"]["status"] == "ready"
