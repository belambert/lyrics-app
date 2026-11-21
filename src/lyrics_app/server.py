"""Live Spotify lyrics + translation.

Run:  uv run lyrics                  (then open http://localhost:5972)
Mock: LYRICS_MOCK=1 uv run lyrics    (no Spotify needed)
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import re
import secrets
import socket
import threading
import time
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

PKG_DIR = Path(__file__).resolve().parent  # src/lyrics_app
PROJECT_DIR = PKG_DIR.parents[1]  # repo root (holds .env and cache/)
STATIC_DIR = PKG_DIR / "static"
load_dotenv(PROJECT_DIR / ".env")  # before importing translate, which reads env vars

import uvicorn  # noqa: E402
from fastapi import FastAPI, HTTPException, Request, Response  # noqa: E402
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from . import spotify_api, translate  # noqa: E402
from .lyrics import (  # noqa: E402
    MOCK_LRC,
    MOCK_TRANSLATION,
    fetch_lyrics,
    fetch_repo,
    parse_lrc,
    parse_plain,
)
from .player import MockPlayer, SpotifyPlayer, WebApiPlayer  # noqa: E402

MOCK = os.getenv("LYRICS_MOCK") == "1"
PLAYER = os.getenv("PLAYER", "auto")  # auto | applescript | web-api
HOST = os.getenv("HOST", "127.0.0.1")  # 0.0.0.0 lets other devices on your network connect
PORT = int(os.getenv("PORT", "5972"))  # LYRC on a phone keypad
CACHE_DIR = Path(os.getenv("CACHE_DIR", PROJECT_DIR / "cache"))
PASSWORD = os.getenv("PASSWORD", "")
PUBLIC_URL = os.getenv("PUBLIC_URL", "").rstrip("/")  # e.g. https://lyrics.fly.dev when hosted
if PUBLIC_URL and not PASSWORD:
    raise SystemExit(
        "Set PASSWORD when PUBLIC_URL is set, or anyone can use your Spotify and API key"
    )
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# Spotify accepts plain http only on a loopback IP; anything else needs https
BASE_URL = PUBLIC_URL or f"http://127.0.0.1:{PORT}"
REDIRECT_URI = f"{BASE_URL}/spotify/callback"
PREFETCH_EVERY_S = 10
RETRY_FAILED_AFTER_S = 60  # how long a failed prefetch waits before trying again
MAX_PREFETCH_RETRIES = 3
VIEWER_IDLE_S = 60  # prefetch only while a page has polled this recently
REPO_RECHECK_S = 600  # how often a song without synced lyrics looks for a new lrc-lyrics file

spotify_api.configure(CACHE_DIR)
players = {"mock": MockPlayer(), "applescript": SpotifyPlayer(), "web-api": WebApiPlayer()}
if PLAYER not in ("auto", "applescript", "web-api"):
    raise SystemExit(f"PLAYER must be auto, applescript or web-api, not {PLAYER!r}")

# track_id -> {"track", "lyrics", "translation"}; mirrors cache/*.json
entries: dict[str, dict[str, Any]] = {}
seen_tracks: dict[str, dict[str, Any]] = {}  # metadata from /api/now, needed for lookups
jobs: dict[str, asyncio.Task] = {}
upcoming_id: str | None = None  # next track in the Spotify queue, set by the prefetch loop
current_id: str | None = None  # track last seen playing, to notice when a new one starts
prefetch_retries: dict[str, list[float]] = {}  # track_id -> [last attempt time, retries so far]
deferred: set[str] = set()  # prefetched while shuffling: lyrics now, translation once it plays
last_viewed = 0.0  # when a page last polled /api/now
repo_checked: dict[str, float] = {}  # track_id -> when lrc-lyrics was last checked

DONE = {"ready", "skipped", "disabled", "error", "not_found"}


def _player() -> MockPlayer | SpotifyPlayer | WebApiPlayer:
    """Checked per call, so logging in to Spotify takes effect without a restart."""
    if MOCK:
        return players["mock"]
    if PLAYER == "auto":
        return players["web-api" if spotify_api.logged_in() else "applescript"]
    return players[PLAYER]


def _cache_path(track_id: str) -> Path:
    return CACHE_DIR / (re.sub(r"[^A-Za-z0-9_.-]", "_", track_id) + ".json")


def _save(track_id: str) -> None:
    e = entries[track_id]
    # Only persist stable results; "not found"/errors get retried next launch.
    if e["lyrics"]["status"] == "ready":
        _cache_path(track_id).write_text(json.dumps(e, ensure_ascii=False, indent=1))


async def _translate(track_id: str) -> None:
    e = entries[track_id]
    lyr = e["lyrics"]
    texts = [l["text"] for l in lyr["lines"]]
    if lyr.get("instrumental") or not any(t.strip() for t in texts):
        e["translation"] = {"status": "skipped"}
        return
    if MOCK:
        await asyncio.sleep(1.5)  # pretend we're calling the model
        e["translation"] = {"status": "ready", **MOCK_TRANSLATION}
        return
    if not translate.available():
        e["translation"] = {"status": "disabled", "error": translate.unavailable_reason()}
        return
    e["translation"] = {"status": "loading"}
    attempts: list[dict[str, Any]] = []
    try:
        result = await translate.translate_lines(
            texts, e["track"]["name"], e["track"]["artist"], attempts
        )
        e["translation"] = {"status": "ready", **result}
    except Exception as ex:
        e["translation"] = {
            "status": "error",
            "error": f"{type(ex).__name__}: {ex}",
            "debug": {
                **translate.describe(),
                "failed_at": time.time() * 1000,
                "lines": sum(1 for t in texts if t.strip()),
                "attempts": attempts,
            },
        }
    _save(track_id)


async def _process(track_id: str) -> None:
    e = entries[track_id]
    start = time.monotonic()
    steps: list[str] = []
    e["lyrics"]["steps"] = steps  # the page polls this while the lookup runs

    def note(text: str) -> None:
        steps.append(f"{time.monotonic() - start:.1f}s  {text}")

    try:
        if MOCK:
            await asyncio.sleep(0.4)
            found = {"synced": True, "instrumental": False, "lines": parse_lrc(MOCK_LRC)}
        else:
            found = await fetch_lyrics(e["track"], note)
    except Exception as ex:
        e["lyrics"] = {"status": "error", "error": f"{type(ex).__name__}: {ex}"}
        e["translation"] = {"status": "skipped"}
        return
    if not found:
        e["lyrics"] = {"status": "not_found"}
        e["translation"] = {"status": "skipped"}
        return
    await _use_lyrics(track_id, found)


async def _use_lyrics(track_id: str, found: dict[str, Any]) -> None:
    e = entries[track_id]
    e["lyrics"] = {"status": "ready", **found}
    _save(track_id)
    if track_id in deferred:
        e["translation"] = {"status": "deferred"}
        return
    await _translate(track_id)


def _repo_check_due(track_id: str, e: dict[str, Any]) -> bool:
    """Whether a song still lacking synced lyrics should look for a new lrc-lyrics file."""
    lyr = e["lyrics"]
    unsynced = lyr["status"] == "ready" and not lyr.get("synced") and lyr.get("source") != "manual"
    return (unsynced or lyr["status"] == "not_found") and (
        time.time() - repo_checked.get(track_id, 0) > REPO_RECHECK_S
    )


async def _recheck_repo(track_id: str) -> None:
    """Swap in an lrc-lyrics file added since this song's lyrics were looked up."""
    repo_checked[track_id] = time.time()
    if found := await fetch_repo(entries[track_id]["track"], lambda _: None):
        await _use_lyrics(track_id, found)


def _start(track_id: str, coro_fn) -> None:
    if (job := jobs.get(track_id)) and not job.done():
        return
    jobs[track_id] = asyncio.create_task(coro_fn(track_id))


def _translation_unusable(e: dict[str, Any]) -> bool:
    """A 'ready' translation with nothing in it: a bad model reply that got cached earlier."""
    t = e.get("translation", {})
    return (
        t.get("status") == "ready"
        and any(l["text"].strip() for l in e["lyrics"]["lines"])
        and not any((s or "").strip() for s in t.get("translations", []))
    )


def _get_entry(track_id: str) -> dict[str, Any] | None:
    if track_id in entries:
        return entries[track_id]
    path = _cache_path(track_id)
    if path.exists():
        entries[track_id] = e = json.loads(path.read_text())
        # Cached lyrics but translation never finished (e.g. key added later) or came back
        # empty -> retry it
        if e.get("translation", {}).get("status") not in (
            "ready",
            "skipped",
        ) or _translation_unusable(e):
            if track_id in deferred:
                e["translation"] = {"status": "deferred"}
            else:
                e["translation"] = {"status": "pending"}
                _start(track_id, _translate)
        return e
    track = seen_tracks.get(track_id)
    if not track:
        return None
    entries[track_id] = {
        "track": track,
        "lyrics": {"status": "loading"},
        "translation": {"status": "pending"},
    }
    _start(track_id, _process)
    return entries[track_id]


def _failed_stage(e: dict[str, Any]) -> str | None:
    """Which step hit an error worth retrying. 'not_found' isn't one: asking again won't help."""
    if e["lyrics"]["status"] == "error":
        return "lyrics"
    if e["translation"]["status"] == "error":
        return "translation"
    return None


def _retry_failed(track_id: str) -> bool:
    """Restart whichever step failed for a track. False if nothing failed or a job is running."""
    e = entries.get(track_id)
    if not e or ((job := jobs.get(track_id)) and not job.done()):
        return False
    if (stage := _failed_stage(e)) == "lyrics":
        e["lyrics"], e["translation"] = {"status": "loading"}, {"status": "pending"}
        _start(track_id, _process)
    elif stage == "translation" and track_id not in deferred:
        e["translation"] = {"status": "pending"}
        _start(track_id, _translate)
    else:
        return False
    return True


def _undefer(track_id: str) -> None:
    """Translate a track prefetched while shuffling, now that it's sure to play."""
    deferred.discard(track_id)
    if (e := entries.get(track_id)) and e["translation"]["status"] == "deferred":
        e["translation"] = {"status": "pending"}
        _start(track_id, _translate)


def _next_status(current: str | None) -> str | None:
    """How the queued track's prefetch went: "ready", "failed", or None (still working/none)."""
    # The loop only refreshes upcoming_id every few seconds, so right after a
    # track change it can still point at the song that just started.
    if not upcoming_id or upcoming_id == current:
        return None
    e = entries.get(upcoming_id)
    if not e:
        return None
    lyrics, trans = e["lyrics"]["status"], e["translation"]["status"]
    if lyrics in ("not_found", "error") or trans == "error":
        return "failed"
    if lyrics == "ready" and (trans in DONE or trans == "deferred"):
        return "ready"
    return None


async def _prefetch_loop() -> None:
    """Look up lyrics + translation for the next queued track before it starts."""
    global upcoming_id
    while True:
        if time.time() - last_viewed > VIEWER_IDLE_S:  # nobody watching: don't spend translations
            await asyncio.sleep(PREFETCH_EVERY_S)
            continue
        try:
            nxt = await spotify_api.next_track()
            upcoming_id = nxt["id"] if nxt else None
            if nxt:
                tid = nxt["id"]
                seen_tracks[tid] = nxt
                # on shuffle the queue is often wrong, so don't pay to translate a guess
                if tid != current_id and await spotify_api.shuffling():
                    deferred.add(tid)
                else:
                    _undefer(tid)
                # No-op if an entry exists; otherwise (new track, or cleared by ↻ Refetch)
                # it starts the background fetch or loads the cache.
                e = _get_entry(tid)
                if e and _failed_stage(e):
                    last, tries = prefetch_retries.setdefault(tid, [time.time(), 0])
                    if tries < MAX_PREFETCH_RETRIES and time.time() - last >= RETRY_FAILED_AFTER_S:
                        prefetch_retries[tid] = [time.time(), tries + 1]
                        _retry_failed(tid)
                elif e and e["lyrics"]["status"] == "ready" and e["translation"]["status"] in DONE:
                    prefetch_retries.pop(tid, None)
        except Exception as ex:  # a flaky network shouldn't kill the loop
            print(f"  prefetch: {type(ex).__name__}: {ex}")
        await asyncio.sleep(PREFETCH_EVERY_S)


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = None
    if not MOCK and spotify_api.enabled():
        task = asyncio.create_task(_prefetch_loop())
    yield
    if task:
        task.cancel()


app = FastAPI(title="Lyrics", lifespan=lifespan)


@app.middleware("http")
async def require_password(request: Request, call_next):
    """HTTP basic auth when PASSWORD is set; browsers ask once and remember it."""
    if PASSWORD and not _password_ok(request.headers.get("authorization", "")):
        return Response("Password required", 401, {"WWW-Authenticate": 'Basic realm="Lyrics"'})
    return await call_next(request)


@app.middleware("http")
async def revalidate_ui(request: Request, call_next):
    """Make browsers check for a new page/CSS/JS on each load; phones otherwise keep stale copies."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"  # still cached, but revalidated (304)
    return response


def _password_ok(header: str) -> bool:
    scheme, _, encoded = header.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        _, _, given = base64.b64decode(encoded, validate=True).decode().partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return False
    return secrets.compare_digest(given.encode(), PASSWORD.encode())  # any username works


# ---------------------------------------------------------------- API


@app.get("/api/now")
async def now() -> dict[str, Any]:
    global current_id, last_viewed
    last_viewed = time.time()
    info = await _player().now_playing()
    current = (info.get("track") or {}).get("id")
    if (t := info.get("track")) and not info.get("is_ad"):
        seen_tracks[t["id"]] = t
        if current != current_id:  # a new song started: give a failed prefetch another go
            current_id = current
            _undefer(current)
            _retry_failed(current)
    # the page's clock (say, a phone's) may disagree with ours; this lets it convert sampled_at
    return {**info, "next_status": _next_status(current), "server_time": time.time() * 1000}


@app.get("/api/lyrics")
async def get_lyrics(id: str) -> dict[str, Any]:
    e = _get_entry(id)
    if e is None:
        raise HTTPException(404, "Unknown track; it must be playing first.")
    _undefer(id)  # the page only asks for the song it's showing
    if not MOCK and _repo_check_due(id, e):
        _start(id, _recheck_repo)
    busy = (job := jobs.get(id)) is not None and not job.done()  # keeps the page polling
    done = e["lyrics"]["status"] in DONE and e["translation"]["status"] in DONE and not busy
    return {**e, "done": done}


@app.post("/api/lyrics/refresh")
async def refresh(id: str) -> dict[str, Any]:
    """Forget the cached result for a track and fetch again (e.g. wrong match)."""
    track = (entries.get(id) or {}).get("track") or seen_tracks.get(id)
    if job := jobs.pop(id, None):  # else the fresh lookup can't start and the song hangs
        job.cancel()
    entries.pop(id, None)
    _cache_path(id).unlink(missing_ok=True)
    if track:
        seen_tracks[id] = track
    return {"ok": True}


class CustomLyrics(BaseModel):
    text: str


@app.post("/api/lyrics/custom")
async def set_custom_lyrics(id: str, body: CustomLyrics) -> dict[str, bool]:
    """Use lyrics the user pasted for a track (plain text, or LRC with [mm:ss.xx] stamps)."""
    track = (entries.get(id) or {}).get("track") or seen_tracks.get(id)
    if not track:
        raise HTTPException(404, "Unknown track; it must be playing first.")
    text = re.sub(r"\n{3,}", "\n\n", body.text.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not text:
        raise HTTPException(400, "Paste some lyrics first.")
    lines = parse_lrc(text)
    synced = len(lines) >= 2
    if not synced:
        lines = parse_plain(text)
    if job := jobs.pop(id, None):  # drop any lookup/translation still running for the old text
        job.cancel()
    entries[id] = {
        "track": track,
        "lyrics": {
            "status": "ready",
            "synced": synced,
            "instrumental": False,
            "lines": lines,
            "source": "manual",
        },
        "translation": {"status": "pending"},
    }
    _save(id)
    _start(id, _translate)
    return {"ok": True}


class Seek(BaseModel):
    position_ms: int


@app.post("/api/seek")
async def seek(body: Seek) -> dict[str, bool]:
    try:
        await _player().seek(body.position_ms)
    except Exception as ex:
        raise HTTPException(500, str(ex))
    return {"ok": True}


@app.get("/spotify/login")
async def spotify_login() -> RedirectResponse:
    if not spotify_api.enabled():
        raise HTTPException(400, "Set SPOTIFY_CLIENT_ID in .env first.")
    return RedirectResponse(spotify_api.authorize_url(REDIRECT_URI))


@app.get("/spotify/callback")
async def spotify_callback(code: str = "", state: str = "", error: str = "") -> HTMLResponse:
    if error or not code:
        raise HTTPException(400, f"Spotify login failed: {error or 'no code returned'}")
    try:
        await spotify_api.finish_login(code, state, REDIRECT_URI)
    except Exception as ex:
        raise HTTPException(400, f"Spotify login failed: {ex}")
    return HTMLResponse(
        "<h3>Connected to Spotify.</h3><p>Lyrics now follow any of your "
        "devices, and upcoming songs are prefetched. You can close this tab.</p>"
    )


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def main() -> None:
    url = PUBLIC_URL or f"http://localhost:{PORT}"
    print(f"\n  Lyrics running at {url}{'  (mock mode)' if MOCK else ''}")
    if not PUBLIC_URL and HOST not in ("127.0.0.1", "localhost"):
        print(
            f"  On your phone (same Wi-Fi): http://{_lan_ip() if HOST == '0.0.0.0' else HOST}:{PORT}"
        )
    if not MOCK:
        web = isinstance(_player(), WebApiPlayer)
        print(f"  Now playing: {'Spotify Web API (any device)' if web else 'Spotify desktop app'}")
    which = translate.backend()
    print(f"  Translation: {which or 'off — ' + translate.unavailable_reason()}")
    if MOCK:
        print("  Prefetch: off (mock mode)\n")
    elif not spotify_api.enabled():
        print("  Prefetch: off — set SPOTIFY_CLIENT_ID in .env to load the next song early\n")
    elif not spotify_api.logged_in():
        print(f"  Prefetch: log in once at {BASE_URL}/spotify/login\n")
    else:
        print("  Prefetch: on\n")
    if os.getenv("NO_BROWSER") != "1":
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")


def _lan_ip() -> str:
    """This machine's address on the local network. Connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
