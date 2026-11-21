"""Moves each track through its two stages, lyrics lookup and then translation.

The stages run as background jobs, at most one per track, and write their results
to a LyricsCache; pages poll for the status. A prefetch loop runs the stages for
the next queued track before it starts.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from collections.abc import Callable, Coroutine
from typing import Any

import httpx

from . import spotify_api, translate
from .cache import LyricsCache
from .config import Settings
from .lyrics import MOCK_LRC, MOCK_TRANSLATION, fetch_lyrics, fetch_repo, parse_lrc
from .models import Lyrics, LyricsResult, NowPlaying, Track, TrackLyrics, TrackLyricsView

PREFETCH_EVERY_S = 10
RETRY_FAILED_AFTER_S = 60  # how long a failed prefetch waits before trying again
MAX_PREFETCH_RETRIES = 3
VIEWER_IDLE_S = 60  # prefetch only while a page has polled this recently
REPO_RECHECK_S = 600  # how often a song without synced lyrics looks for a new lrc-lyrics file
MAX_TRACKS = 300  # tracks kept in memory; the hosted VM has 256 MB

DONE = {"ready", "skipped", "disabled", "error", "not_found"}

Stage = Callable[[str], Coroutine[Any, Any, None]]


class Pipeline:
    def __init__(self, cache: LyricsCache, settings: Settings, client: httpx.AsyncClient) -> None:
        self.cache = cache
        self.settings = settings
        self.client = client
        self.seen: OrderedDict[str, Track] = OrderedDict()  # metadata from playback and the queue
        self.deferred: set[str] = set()  # prefetched while shuffling: translate once it plays
        self.current_id: str | None = None  # track last seen playing, to notice a new one
        self.upcoming_id: str | None = None  # next track in the queue, set by the prefetch loop
        self.last_viewed = 0.0  # when a page last reported what's playing
        self._tasks: dict[str, asyncio.Task] = {}  # running jobs only
        self._retries: dict[str, list[float]] = {}  # track_id -> [last attempt time, retries]
        self._repo_checked: dict[str, float] = {}  # track_id -> when lrc-lyrics was last checked

    # ------------------------------------------------------------ for the routes

    def view(self, track_id: str) -> TrackLyricsView | None:
        """What a page showing this track gets: its entry, and whether it's done changing."""
        tl = self.ensure(track_id)
        if tl is None:
            return None
        self.undefer(track_id)  # pages only ask about the song they're showing
        if not self.settings.mock and self._repo_check_due(track_id, tl):
            self._start(track_id, self._recheck_repo)
        stages_done = tl["lyrics"]["status"] in DONE and tl["translation"]["status"] in DONE
        return {**tl, "done": stages_done and not self._busy(track_id)}

    def playing(self, info: NowPlaying) -> None:
        """Note what's playing; a song that just started gets another go at a failed stage."""
        self.last_viewed = time.time()
        t = info.get("track")
        if not t or info.get("is_ad"):
            return
        self._see(t)
        if t["id"] != self.current_id:
            self.current_id = t["id"]
            self.undefer(t["id"])
            self.retry_failed(t["id"])

    def next_status(self, current: str | None) -> str | None:
        """How the queued track's prefetch went: "ready", "failed", or None (working, or none)."""
        # the loop only refreshes upcoming_id every few seconds, so right after a
        # track change it can still point at the song that just started
        if not self.upcoming_id or self.upcoming_id == current:
            return None
        tl = self.cache.get(self.upcoming_id)
        if not tl:
            return None
        lyrics, trans = tl["lyrics"]["status"], tl["translation"]["status"]
        if lyrics in ("not_found", "error") or trans == "error":
            return "failed"
        if lyrics == "ready" and (trans in DONE or trans == "deferred"):
            return "ready"
        return None

    def track(self, track_id: str) -> Track | None:
        """Metadata for a track that's been playing or queued; None if never seen."""
        tl = self.cache.get(track_id)
        return tl["track"] if tl else self.seen.get(track_id)

    def refetch(self, track_id: str) -> None:
        """Forget a track's result so the next view looks it up again (e.g. a wrong match)."""
        track = self.track(track_id)
        self._cancel(track_id)  # else the fresh lookup can't start and the song hangs
        self.cache.forget(track_id)
        if track:
            self._see(track)

    def use_custom(self, track: Track, lyrics: Lyrics) -> None:
        """Replace a track's lyrics with ones the user pasted, and translate those."""
        track_id = track["id"]
        tl: TrackLyrics = {"track": track, "lyrics": lyrics, "translation": {"status": "pending"}}
        self._cancel(track_id)  # drop any lookup or translation still running for the old text
        self.cache.put(track_id, tl)
        self.cache.save(track_id)
        self._start(track_id, self._translate)
        self._trim()

    # ------------------------------------------------------------ job control

    def ensure(self, track_id: str) -> TrackLyrics | None:
        """The track's entry, loaded from disk or with a lookup started; None if never seen."""
        if tl := self.cache.get(track_id):
            return tl
        if tl := self.cache.load(track_id):
            # the translation never finished (e.g. key added later) or came back empty
            status = tl.get("translation", {}).get("status")
            if status not in ("ready", "skipped") or _translation_unusable(tl):
                if track_id in self.deferred:
                    tl["translation"] = {"status": "deferred"}
                else:
                    self._queue_translation(track_id, tl)
            self._trim()
            return tl
        if not (track := self.seen.get(track_id)):
            return None
        tl = {"track": track, "lyrics": {"status": "loading"}, "translation": {"status": "pending"}}
        self.cache.put(track_id, tl)
        self._start(track_id, self._lookup)
        self._trim()
        return tl

    def retry_failed(self, track_id: str) -> bool:
        """Restart whichever stage failed. False if nothing failed or a job is running."""
        tl = self.cache.get(track_id)
        if not tl or self._busy(track_id):
            return False
        if (stage := _failed_stage(tl)) == "lyrics":
            tl["lyrics"], tl["translation"] = {"status": "loading"}, {"status": "pending"}
            self._start(track_id, self._lookup)
        elif stage == "translation" and track_id not in self.deferred:
            self._queue_translation(track_id, tl)
        else:
            return False
        return True

    def undefer(self, track_id: str) -> None:
        """Translate a track prefetched while shuffling, now that it's sure to play."""
        self.deferred.discard(track_id)
        if (tl := self.cache.get(track_id)) and tl["translation"]["status"] == "deferred":
            self._queue_translation(track_id, tl)

    async def prefetch_loop(self) -> None:
        """Run the stages for the next queued track before it starts."""
        while True:
            # nobody watching: don't spend translations
            if time.time() - self.last_viewed <= VIEWER_IDLE_S:
                try:
                    await self._prefetch_next()
                except Exception as ex:  # a flaky network shouldn't kill the loop
                    print(f"  prefetch: {type(ex).__name__}: {ex}")
            await asyncio.sleep(PREFETCH_EVERY_S)

    async def _prefetch_next(self) -> None:
        nxt = await spotify_api.next_track()
        self.upcoming_id = nxt["id"] if nxt else None
        if not nxt:
            return
        tid = nxt["id"]
        self._see(nxt)
        # on shuffle the queue is often wrong, so don't pay to translate a guess
        if tid != self.current_id and await spotify_api.shuffling():
            self.deferred.add(tid)
        else:
            self.undefer(tid)

        # a no-op if there's an entry; otherwise (new track, or cleared by ↻ Refetch)
        # it starts the lookup or loads the cache
        tl = self.ensure(tid)
        if tl and _failed_stage(tl):
            last, tries = self._retries.setdefault(tid, [time.time(), 0])
            if tries < MAX_PREFETCH_RETRIES and time.time() - last >= RETRY_FAILED_AFTER_S:
                self._retries[tid] = [time.time(), tries + 1]
                self.retry_failed(tid)
        elif tl and tl["lyrics"]["status"] == "ready" and tl["translation"]["status"] in DONE:
            self._retries.pop(tid, None)

    def _start(self, track_id: str, stage: Stage) -> None:
        if self._busy(track_id):
            return
        self._tasks[track_id] = task = asyncio.create_task(stage(track_id))

        def finished(t: asyncio.Task) -> None:
            if self._tasks.get(track_id) is t:  # not already replaced by a newer job
                del self._tasks[track_id]

        task.add_done_callback(finished)

    def _busy(self, track_id: str) -> bool:
        return (task := self._tasks.get(track_id)) is not None and not task.done()

    def _cancel(self, track_id: str) -> None:
        if task := self._tasks.pop(track_id, None):
            task.cancel()

    def _see(self, track: Track) -> None:
        """Note a track's metadata, so a lookup can start for it; keeps the latest MAX_TRACKS."""
        self.seen[track["id"]] = track
        self.seen.move_to_end(track["id"])
        if len(self.seen) > MAX_TRACKS:
            self.seen.popitem(last=False)

    def _trim(self) -> None:
        """Forget the least recently used tracks, except ones a job is still writing into."""
        self.cache.trim(MAX_TRACKS, keep=self._busy)
        known = self.cache.ids() | self.seen.keys()
        self.deferred &= known
        for d in (self._retries, self._repo_checked):
            for tid in d.keys() - known:
                del d[tid]

    def _queue_translation(self, track_id: str, tl: TrackLyrics) -> None:
        tl["translation"] = {"status": "pending"}
        self._start(track_id, self._translate)

    # ------------------------------------------------------------ stages

    async def _lookup(self, track_id: str) -> None:
        tl = self.cache[track_id]
        start = time.monotonic()
        steps: list[str] = []
        tl["lyrics"]["steps"] = steps  # the page polls this while the lookup runs

        def note(text: str) -> None:
            steps.append(f"{time.monotonic() - start:.1f}s  {text}")

        result: LyricsResult | None
        try:
            if self.settings.mock:
                await asyncio.sleep(0.4)
                result = {"synced": True, "instrumental": False, "lines": parse_lrc(MOCK_LRC)}
            else:
                result = await fetch_lyrics(
                    tl["track"], note, repo=self.settings.lyrics_repo, client=self.client
                )
        except Exception as ex:
            tl["lyrics"] = {"status": "error", "error": f"{type(ex).__name__}: {ex}"}
            tl["translation"] = {"status": "skipped"}
            return
        if not result:
            tl["lyrics"] = {"status": "not_found"}
            tl["translation"] = {"status": "skipped"}
            return
        await self._use_lyrics(track_id, result)

    async def _recheck_repo(self, track_id: str) -> None:
        """Swap in an lrc-lyrics file added since this song's lyrics were looked up."""
        self._repo_checked[track_id] = time.time()
        tl = self.cache[track_id]
        repo = self.settings.lyrics_repo
        if result := await fetch_repo(tl["track"], lambda _: None, repo=repo, client=self.client):
            await self._use_lyrics(track_id, result)

    async def _use_lyrics(self, track_id: str, result: LyricsResult) -> None:
        tl = self.cache[track_id]
        tl["lyrics"] = {"status": "ready", **result}
        self.cache.save(track_id)
        if track_id in self.deferred:
            tl["translation"] = {"status": "deferred"}
            return
        await self._translate(track_id)

    async def _translate(self, track_id: str) -> None:
        tl = self.cache[track_id]
        lyr = tl["lyrics"]
        texts = [l["text"] for l in lyr["lines"]]
        if lyr.get("instrumental") or not any(t.strip() for t in texts):
            tl["translation"] = {"status": "skipped"}
            return
        if self.settings.mock:
            await asyncio.sleep(1.5)  # pretend we're calling the model
            tl["translation"] = {"status": "ready", **MOCK_TRANSLATION}
            return
        if not translate.available(self.settings):
            tl["translation"] = {"status": "disabled", "error": translate.unavailable_reason()}
            return

        tl["translation"] = {"status": "loading"}
        attempts: list[dict[str, Any]] = []
        try:
            result = await translate.translate_lines(
                texts,
                tl["track"]["name"],
                tl["track"]["artist"],
                self.settings,
                self.client,
                attempts,
            )
            tl["translation"] = {"status": "ready", **result}
        except Exception as ex:
            tl["translation"] = {
                "status": "error",
                "error": f"{type(ex).__name__}: {ex}",
                "debug": {
                    **translate.describe(self.settings),
                    "failed_at": time.time() * 1000,
                    "lines": sum(1 for t in texts if t.strip()),
                    "attempts": attempts,
                },
            }
        self.cache.save(track_id)

    def _repo_check_due(self, track_id: str, tl: TrackLyrics) -> bool:
        """Whether a song still lacking synced lyrics should look for a new lrc-lyrics file."""
        lyr = tl["lyrics"]
        manual = lyr.get("source") == "manual"
        unsynced = lyr["status"] == "ready" and not lyr.get("synced") and not manual
        return (unsynced or lyr["status"] == "not_found") and (
            time.time() - self._repo_checked.get(track_id, 0) > REPO_RECHECK_S
        )


def _failed_stage(tl: TrackLyrics) -> str | None:
    """Which stage hit an error worth retrying. 'not_found' isn't one: asking again won't help."""
    if tl["lyrics"]["status"] == "error":
        return "lyrics"
    if tl["translation"]["status"] == "error":
        return "translation"
    return None


def _translation_unusable(tl: TrackLyrics) -> bool:
    """A 'ready' translation with nothing in it: a bad model reply that got cached earlier."""
    t = tl.get("translation", {})
    return (
        t.get("status") == "ready"
        and any(l["text"].strip() for l in tl["lyrics"]["lines"])
        and not any((s or "").strip() for s in t.get("translations", []))
    )
