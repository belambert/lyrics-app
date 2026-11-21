import asyncio
import time

import httpx
import pytest

from lyrics_app import pipeline as pl
from lyrics_app.cache import LyricsCache
from lyrics_app.config import Settings
from lyrics_app.pipeline import Pipeline


@pytest.fixture
def make(tmp_path):
    """A fresh pipeline, in mock mode unless told otherwise."""

    def make(**changes) -> Pipeline:
        s = Settings(**{"mock": True, "cache_dir": tmp_path, **changes})
        offline = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
        return Pipeline(LyricsCache(tmp_path), s, offline)

    return make


async def lyrics_found(track, note, repo, client):
    return {"synced": True, "instrumental": False, "lines": [{"t": 0, "text": "hola"}]}


def test_lookup_steps_are_visible_while_running(make, monkeypatch):
    pipe, seen = make(mock=False), []

    async def fetch(track, note, repo, client):
        note("Checking")
        seen.extend(pipe.cache["steps"]["lyrics"]["steps"])

    monkeypatch.setattr(pl, "fetch_lyrics", fetch)
    entry = {"track": {}, "lyrics": {"status": "loading"}, "translation": {"status": "pending"}}
    pipe.cache.put("steps", entry)

    asyncio.run(pipe._lookup("steps"))

    assert len(seen) == 1 and seen[0].endswith("s  Checking")
    assert entry["lyrics"] == {"status": "not_found"}


def test_translation_failure_exposes_debug_info(make, monkeypatch):
    async def fail(lines, title, artist, s, client, attempts):
        attempts.append({"problem": "Bad JSON", "response": "nope", "seconds": 1.5})
        raise ValueError("unusable")

    pipe = make(mock=False)
    monkeypatch.setattr(pl.translate, "available", lambda _: True)
    monkeypatch.setattr(pl.translate, "translate_lines", fail)
    track = {"name": "Song", "artist": "Artist"}
    lyrics = {"status": "ready", "lines": [{"text": "hola"}, {"text": " "}]}
    pipe.cache.put("dbg", {"track": track, "lyrics": lyrics})

    asyncio.run(pipe._translate("dbg"))

    t = pipe.cache["dbg"]["translation"]
    assert t["status"] == "error" and t["error"] == "ValueError: unusable"
    assert t["debug"]["lines"] == 1
    assert t["debug"]["attempts"][0]["response"] == "nope"


def test_shuffle_prefetch_translates_only_once_the_song_plays(make):
    pipe, tid = make(), "mock:track:shuffled"

    async def go():
        pipe.seen[tid] = {"id": tid, "name": "Guess", "artist": "Queue"}
        pipe.deferred.add(tid)
        pipe.ensure(tid)
        await pipe._tasks[tid]
        assert pipe.cache[tid]["lyrics"]["status"] == "ready"
        assert pipe.cache[tid]["translation"]["status"] == "deferred"

        pipe.undefer(tid)
        await pipe._tasks[tid]
        assert pipe.cache[tid]["translation"]["status"] == "ready"
        assert tid not in pipe.deferred

    asyncio.run(go())


def test_cached_plain_lyrics_pick_up_a_new_repo_file(make, monkeypatch):
    pipe, tid = make(mock=False), "spotify:track:plain"
    monkeypatch.setattr(pl, "fetch_repo", lyrics_found)
    monkeypatch.setattr(pl.translate, "available", lambda _: False)
    lyrics = {"status": "ready", "synced": False, "lines": [{"t": None, "text": "hi"}]}
    pipe.cache.put(
        tid, {"track": {"id": tid}, "lyrics": lyrics, "translation": {"status": "skipped"}}
    )

    async def go():
        assert not pipe.view(tid)["done"]  # still checking
        await pipe._tasks[tid]
        return pipe.view(tid)

    e = asyncio.run(go())
    assert e["done"] and e["lyrics"]["synced"]
    assert e["translation"]["status"] == "disabled"


def test_repo_recheck_is_throttled_and_skips_pasted_lyrics(make):
    pipe = make()
    plain = {"track": {}, "lyrics": {"status": "ready", "synced": False}}
    manual = {"track": {}, "lyrics": {"status": "ready", "synced": False, "source": "manual"}}
    synced = {"track": {}, "lyrics": {"status": "ready", "synced": True}}
    missing = {"track": {}, "lyrics": {"status": "not_found"}}
    pipe._repo_checked["recent"] = time.time()

    assert pipe._repo_check_due("a", plain) and pipe._repo_check_due("b", missing)
    assert not pipe._repo_check_due("recent", plain)
    assert not pipe._repo_check_due("c", manual) and not pipe._repo_check_due("d", synced)


def test_refetch_during_a_translation_starts_a_fresh_lookup(make, monkeypatch):
    async def slow(texts, title, artist, s, client, attempts):
        await asyncio.sleep(10)

    pipe, tid = make(mock=False), "mock:track:busy"
    monkeypatch.setattr(pl, "fetch_lyrics", lyrics_found)
    monkeypatch.setattr(pl.translate, "available", lambda _: True)
    monkeypatch.setattr(pl.translate, "translate_lines", slow)
    pipe.seen[tid] = {"id": tid, "name": "Song", "artist": "A"}

    async def go():
        pipe.ensure(tid)
        while pipe.cache[tid]["translation"]["status"] != "loading":
            await asyncio.sleep(0.05)
        pipe.refetch(tid)
        pipe.ensure(tid)
        while pipe.cache[tid]["lyrics"]["status"] == "loading":
            await asyncio.sleep(0.05)
        pipe._cancel(tid)

    asyncio.run(asyncio.wait_for(go(), 5))
    assert pipe.cache[tid]["lyrics"]["status"] == "ready"


def test_new_song_retries_a_failed_stage(make):
    pipe, tid = make(), "mock:track:1"
    track = {"id": tid, "name": "Song", "artist": "A"}
    failed = {"status": "error", "error": "boom"}
    pipe.cache.put(tid, {"track": track, "lyrics": failed, "translation": {"status": "skipped"}})

    async def go():
        pipe.playing({"track": track, "is_ad": False})
        assert pipe.cache[tid]["lyrics"]["status"] == "loading"
        await pipe._tasks[tid]

    asyncio.run(go())
    assert pipe.cache[tid]["lyrics"]["status"] == "ready"
    assert pipe.current_id == tid


def test_old_tracks_are_evicted_and_reload_from_disk(make, monkeypatch):
    monkeypatch.setattr(pl, "MAX_TRACKS", 2)
    pipe = make()
    ids = [f"mock:track:{i}" for i in range(3)]

    async def play_all():
        for tid in ids:
            pipe.playing({"track": {"id": tid, "name": "Song", "artist": "A"}, "is_ad": False})
            pipe._retries[tid] = [time.time(), 1]
            pipe.ensure(tid)
            await pipe._tasks[tid]
            await asyncio.sleep(0)  # let the done callback run
        assert not pipe._tasks  # finished jobs are dropped

    asyncio.run(play_all())
    first = ids[0]
    assert pipe.cache.get(first) is None and first not in pipe.seen
    assert set(pipe._retries) == set(ids[1:])

    async def view_again():
        e = pipe.view(first)
        await pipe._tasks[first]  # the translation, which mock mode doesn't save
        return e

    e = asyncio.run(view_again())
    assert e["lyrics"]["status"] == "ready" and e["lyrics"]["lines"]
    assert pipe.cache[first]["translation"]["status"] == "ready"


def test_tracks_with_a_running_job_are_not_evicted(make, monkeypatch):
    async def slow(track, note, repo, client):
        await asyncio.sleep(10)

    monkeypatch.setattr(pl, "MAX_TRACKS", 1)
    monkeypatch.setattr(pl, "fetch_lyrics", slow)
    pipe = make(mock=False)

    async def go():
        for tid in ("a", "b"):
            pipe.seen[tid] = {"id": tid, "name": "Song", "artist": "A"}
            pipe.ensure(tid)
        assert set(pipe.cache.ids()) == {"a", "b"}
        for tid in ("a", "b"):
            pipe._cancel(tid)

    asyncio.run(go())
