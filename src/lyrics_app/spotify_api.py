"""Finds the next track in your Spotify queue via the Spotify Web API.

The desktop app's AppleScript interface can't see the queue, so this logs in
once with the PKCE flow (needs only a client ID, no secret) and keeps the
token in the cache folder. It's optional: without SPOTIFY_CLIENT_ID the app
works as before, it just can't fetch lyrics ahead of time.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

CLIENT_ID = os.getenv("SPOTIFY_CLIENT_ID", "").strip()
SCOPES = "user-read-playback-state user-read-currently-playing"
AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
QUEUE_URL = "https://api.spotify.com/v1/me/player/queue"

_verifiers: dict[str, str] = {}  # state -> PKCE code verifier, for logins in flight
_token: dict[str, Any] | None = None
_token_path: Path | None = None


def configure(cache_dir: Path) -> None:
    """Point at the cache folder and load a previously saved login, if any."""
    global _token, _token_path
    _token_path = cache_dir / "spotify_token.json"
    if _token_path.exists():
        _token = json.loads(_token_path.read_text())


def enabled() -> bool:
    return bool(CLIENT_ID)


def logged_in() -> bool:
    return _token is not None


def authorize_url(redirect_uri: str) -> str:
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(16)
    _verifiers[state] = verifier
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    return AUTH_URL + "?" + urlencode({
        "client_id": CLIENT_ID,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": SCOPES,
        "state": state,
        "code_challenge_method": "S256",
        "code_challenge": challenge.decode(),
    })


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
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(TOKEN_URL, data={"client_id": CLIENT_ID, **form})
    r.raise_for_status()
    _store(r.json())


async def finish_login(code: str, state: str, redirect_uri: str) -> None:
    verifier = _verifiers.pop(state, None)
    if verifier is None:
        raise ValueError("Unknown or expired login attempt; start again at /spotify/login.")
    await _token_request({
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "code_verifier": verifier,
    })


async def _access_token() -> str | None:
    global _token
    if _token is None:
        return None
    if _token["expires_at"] - 60 < time.time():
        try:
            await _token_request({"grant_type": "refresh_token",
                                  "refresh_token": _token["refresh_token"]})
        except httpx.HTTPStatusError:  # revoked or expired: log in again
            _token = None
            if _token_path:
                _token_path.unlink(missing_ok=True)
            return None
    return _token["access_token"]


async def next_track() -> dict[str, Any] | None:
    """The track that will play next, shaped like player.py's track dicts."""
    token = await _access_token()
    if not token:
        return None
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.get(QUEUE_URL, headers={"Authorization": f"Bearer {token}"})
    if r.status_code != 200:  # 204 = nothing playing; 429/5xx = try again next poll
        return None
    queue = r.json().get("queue") or []
    t = queue[0] if queue else None
    if not t or t.get("type") != "track":  # skip podcast episodes and ads
        return None
    images = t["album"].get("images") or []
    return {
        "id": t["uri"],
        "name": t["name"],
        "artist": t["artists"][0]["name"] if t["artists"] else "",
        "album": t["album"]["name"],
        "duration_ms": t["duration_ms"],
        "artwork_url": images[0]["url"] if images else None,
    }
