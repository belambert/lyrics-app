import asyncio

import httpx
import pytest

from lyrics_app import pipeline as pl
from lyrics_app.cache import LyricsCache
from lyrics_app.config import Settings
from lyrics_app.pipeline import Pipeline


def song(tid):
    return {
        "id": tid,
        "name": "Song",
        "artist": "A",
        "album": "B",
        "duration_ms": 1,
        "artwork_url": None,
    }


@pytest.fixture
def make(tmp_path):
    """A fresh pipeline, in mock mode unless told otherwise."""

    def make(**changes) -> Pipeline:
        s = Settings(**{"mock": True, "cache_dir": tmp_path, **changes})
        offline = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
        return Pipeline(LyricsCache(tmp_path), s, offline)

    return make


async def lyrics_found(track, log, client):
    return {"synced": True, "instrumental": False, "lines": [{"t": 0, "text": "hola"}]}


def test_lookup_steps_are_visible_while_running_and_kept(make, monkeypatch):
    pipe, seen = make(mock=False), []

    async def fetch(track, log, client):
        log.attempt("LRCLIB", "exact match", "q: x")
        seen.extend(pipe.cache["steps"]["lyrics"]["steps"])
        raise RuntimeError("down")

    monkeypatch.setattr(pl, "fetch_lyrics", fetch)
    entry = {"track": song("steps"), "lyrics": {"status": "loading"}}
    pipe.cache.put("steps", entry)

    asyncio.run(pipe._lookup("steps"))

    assert [s["method"] for s in seen] == ["exact match"]
    [step] = entry["lyrics"]["steps"]
    assert step["outcome"] == "failed" and step["detail"] == "RuntimeError: down"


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


def test_refetch_during_a_translation_starts_a_fresh_lookup(make, monkeypatch):
    async def slow(texts, title, artist, s, client, attempts):
        await asyncio.sleep(10)

    pipe, tid = make(mock=False), "mock:track:busy"
    monkeypatch.setattr(pl, "fetch_lyrics", lyrics_found)
    monkeypatch.setattr(pl.translate, "available", lambda _: True)
    monkeypatch.setattr(pl.translate, "translate_lines", slow)
    pipe.seen[tid] = song(tid)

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
    track = song(tid)
    failed = {"status": "error", "error": "boom"}
    pipe.cache.put(tid, {"track": track, "lyrics": failed, "translation": {"status": "skipped"}})

    async def go():
        pipe.playing({"track": track, "is_ad": False})
        assert pipe.cache[tid]["lyrics"]["status"] == "loading"
        await pipe._tasks[tid]

    asyncio.run(go())
    assert pipe.cache[tid]["lyrics"]["status"] == "ready"
    assert pipe.current_id == tid


@pytest.mark.parametrize("saved, translated", [("old", 1), ("hola", 0)])
def test_starting_a_saved_song_swaps_in_a_changed_custom_file(make, monkeypatch, saved, translated):
    calls = []

    async def translate_lines(texts, *_):
        calls.append(texts)
        return {"translations": ["new"]}

    pipe, tid = make(mock=False), "spotify:track:1"
    monkeypatch.setattr(pl, "fetch_custom", lyrics_found)
    monkeypatch.setattr(pl.translate, "available", lambda _: True)
    monkeypatch.setattr(pl.translate, "translate_lines", translate_lines)
    lyrics = {"status": "ready", "synced": True, "lines": [{"t": 0, "text": saved}]}
    translation = {"status": "ready", "translations": ["saved"]}
    pipe.cache.put(tid, {"track": song(tid), "lyrics": lyrics, "translation": translation})

    async def go():
        pipe.playing({"track": song(tid), "is_ad": False})
        assert not pipe.view(tid)["done"]  # so the page keeps watching
        await pipe._tasks[tid]
        return pipe.view(tid)

    view = asyncio.run(go())
    assert view["done"] and view["lyrics"]["lines"] == [{"t": 0, "text": "hola"}]
    assert len(calls) == translated


def test_custom_file_wins_over_lrclib(make, monkeypatch):
    async def lrclib(track, log, client):
        pytest.fail("LRCLIB was queried")

    pipe, tid = make(mock=False), "spotify:track:1"
    monkeypatch.setattr(pl, "fetch_custom", lyrics_found)
    monkeypatch.setattr(pl, "fetch_lyrics", lrclib)
    pipe.cache.put(tid, {"track": song(tid), "lyrics": {"status": "loading"}})

    asyncio.run(pipe._lookup(tid))
    assert pipe.cache[tid]["lyrics"]["status"] == "ready"


def test_old_tracks_are_evicted_and_reload_from_disk(make, monkeypatch):
    monkeypatch.setattr(pl, "MAX_TRACKS", 2)
    pipe = make()
    ids = [f"mock:track:{i}" for i in range(3)]

    async def play_all():
        for tid in ids:
            pipe.playing({"track": song(tid), "is_ad": False})
            pipe.ensure(tid)
            await pipe._tasks[tid]
            await asyncio.sleep(0)  # let the done callback run
        assert not pipe._tasks  # finished jobs are dropped

    asyncio.run(play_all())
    first = ids[0]
    assert pipe.cache.get(first) is None and first not in pipe.seen

    async def view_again():
        e = pipe.view(first)
        await pipe._tasks[first]  # the translation, which mock mode doesn't save
        return e

    e = asyncio.run(view_again())
    assert e["lyrics"]["status"] == "ready" and e["lyrics"]["lines"]
    assert pipe.cache[first]["translation"]["status"] == "ready"


def test_tracks_with_a_running_job_are_not_evicted(make, monkeypatch):
    async def slow(track, log, repo, client):
        await asyncio.sleep(10)

    monkeypatch.setattr(pl, "MAX_TRACKS", 1)
    monkeypatch.setattr(pl, "fetch_lyrics", slow)
    pipe = make(mock=False)

    async def go():
        for tid in ("a", "b"):
            pipe.seen[tid] = song(tid)
            pipe.ensure(tid)
        assert set(pipe.cache.ids()) == {"a", "b"}
        for tid in ("a", "b"):
            pipe._cancel(tid)

    asyncio.run(go())
