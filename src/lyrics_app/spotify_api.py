"""Talks to the Spotify Web API: what's playing on any device, seeking, and the queue.

Logs in once with the PKCE flow (needs only a client ID, no secret) and keeps
the token in the cache folder. Outside mock mode, it's the only way the app
knows what's playing.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

from .models import NowPlaying, Track

SCOPES = "user-read-playback-state user-read-currently-playing user-modify-playback-state"
AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API_URL = "https://api.spotify.com/v1/me/player"

_client_id = ""
_http_client: httpx.AsyncClient  # set by use_http_client() once the app starts
_refresh_lock: asyncio.Lock  # likewise, so it belongs to the app's event loop
_verifiers: dict[str, str] = {}  # state -> PKCE code verifier, for logins in flight
_token: dict[str, Any] | None = None
_token_path: Path | None = None


def configure(client_id: str, cache_dir: Path) -> None:
    """Set the app's client ID and load a login saved in the cache folder, if any."""
    global _client_id, _token, _token_path
    _client_id = client_id
    _token_path = cache_dir / "spotify_token.json"
    if _token_path.exists():
        _token = json.loads(_token_path.read_text())


def use_http_client(client: httpx.AsyncClient) -> None:
    """Send requests through the app's shared HTTP client."""
    global _http_client, _refresh_lock
    _http_client = client
    _refresh_lock = asyncio.Lock()


def enabled() -> bool:
    return bool(_client_id)


def logged_in() -> bool:
    return _token is not None


def authorize_url(redirect_uri: str) -> str:
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(16)
    _verifiers[state] = verifier
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    return (
        AUTH_URL
        + "?"
        + urlencode(
            {
                "client_id": _client_id,
                "response_type": "code",
                "redirect_uri": redirect_uri,
                "scope": SCOPES,
                "state": state,
                "code_challenge_method": "S256",
                "code_challenge": challenge.decode(),
            }
        )
    )


def _store(data: dict[str, Any]) -> None:
    global _token
    # A refresh response may omit the refresh token; keep the one we had.
    refresh = data.get("refresh_token") or (_token or {}).get("refresh_token")
    _token = {
        "access_token": data["access_token"],
        "refresh_token": refresh,
        "expires_at": time.time() + data.get("expires_in", 3600),
    }
    if _token_path:
        _token_path.write_text(json.dumps(_token))


async def _token_request(form: dict[str, str]) -> None:
    r = await _http_client.post(TOKEN_URL, data={"client_id": _client_id, **form}, timeout=15)
    r.raise_for_status()
    _store(r.json())


async def finish_login(code: str, state: str, redirect_uri: str) -> None:
    verifier = _verifiers.pop(state, None)
    if verifier is None:
        raise ValueError("Unknown or expired login attempt; start again at /spotify/login.")
    await _token_request(
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        }
    )


async def _access_token() -> str | None:
    if _token is not None and not _expiring(_token):
        return _token["access_token"]
    # one refresh at a time; callers that waited reuse its result instead of refreshing again
    async with _refresh_lock:
        if _token is not None and _expiring(_token):
            await _refresh(_token["refresh_token"])
    return _token["access_token"] if _token else None


def _expiring(token: dict[str, Any]) -> bool:
    return token["expires_at"] - 60 < time.time()


async def _refresh(refresh_token: str) -> None:
    global _token
    try:
        await _token_request({"grant_type": "refresh_token", "refresh_token": refresh_token})
    except httpx.HTTPStatusError:  # revoked or expired: log in again
        _token = None
        if _token_path:
            _token_path.unlink(missing_ok=True)


class RateLimited(Exception):
    def __init__(self, retry_after: float) -> None:
        super().__init__(f"Spotify rate limit; retry in {retry_after:.0f}s")
        self.retry_after = retry_after


async def now_playing() -> NowPlaying | None:
    """What's playing on any of your devices, shaped like player.py's results. None if logged out."""
    started = time.time()
    r = await _call("GET", "/currently-playing")
    if r is None:
        return None
    sampled_at = (
        (started + time.time()) / 2 * 1000
    )  # Spotify's own timestamp is when playback last changed
    if r.status_code == 204:
        return {"state": "stopped"}
    r.raise_for_status()

    data = r.json()
    if data.get("currently_playing_type") == "ad":
        return {"state": "playing", "is_ad": True, "track": None}
    if not data.get("item") or data["item"].get("type") != "track":  # podcasts, or between tracks
        return {"state": "stopped"}
    return {
        "state": "playing" if data["is_playing"] else "paused",
        "is_ad": False,
        "track": _track(data["item"]),
        "position_ms": data.get("progress_ms") or 0,
        "sampled_at": sampled_at,
    }


async def seek(position_ms: int) -> None:
    r = await _call("PUT", "/seek", position_ms=max(0, position_ms))
    if r is None:
        raise RuntimeError("Not logged in to Spotify")
    if r.status_code == 403:  # free account, or a login from before seeking needed this scope
        raise RuntimeError(
            "Spotify refused to seek: it needs Premium, and you may need to "
            "log in again at /spotify/login"
        )
    r.raise_for_status()


async def next_track() -> Track | None:
    """The track that will play next, shaped like player.py's track dicts."""
    try:
        r = await _call("GET", "/queue")
    except RateLimited:
        return None
    if r is None or r.status_code != 200:  # 204 = nothing playing; 5xx = try again next poll
        return None
    queue = r.json().get("queue") or []
    t = queue[0] if queue else None
    if not t or t.get("type") != "track":  # skip podcast episodes and ads
        return None
    return _track(t)


async def shuffling() -> bool:
    """Whether shuffle is on, in which case /queue often doesn't match what plays next."""
    try:
        r = await _call("GET", "")
    except RateLimited:
        return True  # unknown; assume the guess is unreliable
    if r is None or r.status_code != 200:
        return False
    d = r.json()
    return bool(d.get("shuffle_state") or d.get("smart_shuffle"))


async def _call(method: str, path: str, **params: Any) -> httpx.Response | None:
    token = await _access_token()
    if not token:
        return None
    r = await _http_client.request(
        method, API_URL + path, params=params, headers={"Authorization": f"Bearer {token}"}
    )
    if r.status_code == 429:
        raise RateLimited(float(r.headers.get("Retry-After", 5)))
    return r


def _track(t: dict[str, Any]) -> Track:
    images = t["album"].get("images") or []
    return {
        "id": t["uri"],
        "name": t["name"],
        "artist": t["artists"][0]["name"] if t["artists"] else "",
        "album": t["album"]["name"],
        "duration_ms": t["duration_ms"],
        "artwork_url": images[0]["url"] if images else None,
    }
