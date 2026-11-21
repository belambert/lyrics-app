"""Live Spotify lyrics + translation.

Run:  uv run lyrics                  (then open http://localhost:5972)
Mock: LYRICS_MOCK=1 uv run lyrics    (no Spotify needed)
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import re
import secrets
import socket
import threading
import time
import webbrowser
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import FrameType
from typing import Annotated, Any
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.sse import EventSourceResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, spotify_api, translate
from .cache import LyricsCache
from .config import USER_AGENT, Settings
from .lyrics import parse_lrc, parse_plain
from .models import Lyrics, TrackLyricsView
from .pipeline import Pipeline
from .player import MockPlayer, Player, WebApiPlayer

STATIC_DIR = Path(__file__).resolve().parent / "static"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
EVENTS_CHECK_S = 0.25  # how often a lyrics stream looks for changes; in memory, so cheap
EVENTS_MAX_S = 600  # end a stream that's been open this long; the page reconnects

# set by configure() before the app starts
settings: Settings
player: Player
pipeline: Pipeline  # set by lifespan() as the app starts
stopping = False  # the server is shutting down


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Open the shared HTTP client and start the pipeline; close both on shutdown."""
    global pipeline
    # one client for every service: it keeps a connection pool per host
    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, timeout=10) as client:
        spotify_api.use_http_client(client)
        pipeline = Pipeline(LyricsCache(settings.cache_dir), settings, client)
        task = None
        if not settings.mock and spotify_api.enabled():
            task = asyncio.create_task(pipeline.prefetch_loop())
        yield
        if task:
            task.cancel()


app = FastAPI(title="Lyrics", lifespan=lifespan)


@app.middleware("http")
async def require_password(request: Request, call_next):
    """HTTP basic auth when settings.password is set; browsers ask once and remember it."""
    if settings.password and not _password_ok(request.headers.get("authorization", "")):
        return Response("Password required", 401, {"WWW-Authenticate": 'Basic realm="Lyrics"'})
    return await call_next(request)


@app.middleware("http")
async def reject_cross_site(request: Request, call_next):
    """Refuse cross-site POSTs etc., since browsers attach basic auth to them automatically."""
    if request.method not in SAFE_METHODS and _cross_site(request):
        return Response("Cross-site request refused", 403)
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
    except binascii.Error, UnicodeDecodeError:
        return False
    return secrets.compare_digest(given.encode(), settings.password.encode())  # any username works


def _cross_site(request: Request) -> bool:
    # "none" means the user did it directly (typed URL, bookmark)
    if site := request.headers.get("sec-fetch-site"):
        return site not in ("same-origin", "none")
    # older browsers: Origin's host must match Host, which Fly's proxy keeps as the public host
    if origin := request.headers.get("origin"):
        return urlsplit(origin).netloc != request.headers.get("host")
    return False  # not a browser (curl, scripts), so no ambient credentials to abuse


# ---------------------------------------------------------------- API


@app.get("/api/now")
async def now() -> dict[str, Any]:
    info = await player.now_playing()
    pipeline.playing(info)
    current = t["id"] if (t := info.get("track")) else None
    # the page's clock (say, a phone's) may disagree with ours; this lets it convert sampled_at
    return {**info, "next_status": pipeline.next_status(current), "server_time": time.time() * 1000}


@app.get("/api/lyrics")
async def get_lyrics(id: str) -> TrackLyricsView:
    return await _view(id)


async def _view(id: str) -> TrackLyricsView:
    # async, so FastAPI runs it as a dependency on the event loop, where jobs can start
    if (view := pipeline.view(id)) is None:
        raise HTTPException(404, "Unknown track; it must be playing first.")
    return view


@app.get("/api/lyrics/events", response_class=EventSourceResponse)
async def lyrics_events(
    id: str, request: Request, first: Annotated[TrackLyricsView, Depends(_view)]
) -> AsyncIterator[TrackLyricsView]:
    """Server-sent events: the track's entry now and each time it changes, until it's done."""
    view: TrackLyricsView | None = first
    last, end = "", time.monotonic() + EVENTS_MAX_S
    while view and not stopping and time.monotonic() < end and not await request.is_disconnected():
        if (data := json.dumps(view)) != last:
            last = data
            yield view
            if view["done"]:
                return
        await asyncio.sleep(EVENTS_CHECK_S)
        view = pipeline.view(id)


@app.post("/api/lyrics/refresh")
async def refresh(id: str) -> dict[str, bool]:
    """Forget the cached result for a track and fetch again (e.g. wrong match)."""
    pipeline.refetch(id)
    return {"ok": True}


class CustomLyrics(BaseModel):
    text: str


@app.post("/api/lyrics/custom")
async def set_custom_lyrics(id: str, body: CustomLyrics) -> dict[str, bool]:
    """Use lyrics the user pasted for a track (plain text, or LRC with [mm:ss.xx] stamps)."""
    if not (track := pipeline.track(id)):
        raise HTTPException(404, "Unknown track; it must be playing first.")
    text = re.sub(r"\n{3,}", "\n\n", body.text.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if not text:
        raise HTTPException(400, "Paste some lyrics first.")
    lines = parse_lrc(text)
    synced = len(lines) >= 2
    if not synced:
        lines = parse_plain(text)
    lyrics: Lyrics = {
        "status": "ready",
        "synced": synced,
        "instrumental": False,
        "lines": lines,
        "source": "manual",
    }
    pipeline.use_custom(track, lyrics)
    return {"ok": True}


class Seek(BaseModel):
    position_ms: int


@app.post("/api/seek")
async def seek(body: Seek) -> dict[str, bool]:
    try:
        await player.seek(body.position_ms)
    except Exception as ex:
        raise HTTPException(500, str(ex))
    return {"ok": True}


@app.get("/spotify/login")
async def spotify_login() -> RedirectResponse:
    if not spotify_api.enabled():
        raise HTTPException(400, "Set SPOTIFY_CLIENT_ID in .env first.")
    return RedirectResponse(spotify_api.authorize_url(settings.redirect_uri))


@app.get("/spotify/callback")
async def spotify_callback(code: str = "", state: str = "", error: str = "") -> HTMLResponse:
    if error or not code:
        raise HTTPException(400, f"Spotify login failed: {error or 'no code returned'}")
    try:
        await spotify_api.finish_login(code, state, settings.redirect_uri)
    except Exception as ex:
        raise HTTPException(400, f"Spotify login failed: {ex}")
    return HTMLResponse(
        "<h3>Connected to Spotify.</h3><p>Lyrics now follow whatever's playing on "
        "any of your devices. You can close this tab.</p>"
    )


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def main() -> None:
    s = config.load()
    configure(s)
    url = s.public_url or f"http://localhost:{s.port}"
    print(f"\n  Lyrics running at {url}{'  (mock mode)' if s.mock else ''}")
    if not s.public_url and s.host not in ("127.0.0.1", "localhost"):
        lan = _lan_ip() if s.host == "0.0.0.0" else s.host
        print(f"  On your phone (same Wi-Fi): http://{lan}:{s.port}")
    which = translate.backend(s)
    print(f"  Translation: {which or 'off — ' + translate.unavailable_reason()}")
    if s.mock:
        print("  Prefetch: off (mock mode)\n")
    elif not spotify_api.enabled():
        print("  Spotify: set SPOTIFY_CLIENT_ID in .env, then restart and log in\n")
    elif not spotify_api.logged_in():
        print(f"  Spotify: log in once at {s.base_url}/spotify/login\n")
    else:
        print("  Spotify: logged in\n")
    if s.open_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    _Server(uvicorn.Config(app, host=s.host, port=s.port, log_level="warning")).run()


class _Server(uvicorn.Server):
    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        """End the lyrics event streams too: shutdown waits for open responses to finish."""
        global stopping
        stopping = True
        super().handle_exit(sig, frame)


def configure(s: Settings) -> None:
    """Apply settings; must run before the app serves requests."""
    global settings, player
    settings = s
    s.cache_dir.mkdir(parents=True, exist_ok=True)
    spotify_api.configure(s.spotify_client_id, s.cache_dir)
    player = MockPlayer() if s.mock else WebApiPlayer()


def _lan_ip() -> str:
    """This machine's address on the local network. Connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
