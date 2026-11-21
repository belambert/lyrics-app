"""Reads what Spotify is playing.

WebApiPlayer asks the Spotify Web API, which sees every device on your account.
MockPlayer fakes a looping track so you can work on the UI without Spotify (set
LYRICS_MOCK=1).
"""

from __future__ import annotations

import asyncio
import time
from typing import Protocol

from . import spotify_api
from .models import NowPlaying


class Player(Protocol):
    async def now_playing(self) -> NowPlaying: ...

    async def seek(self, position_ms: int) -> None: ...


class WebApiPlayer:
    """Playback on any of your devices, via the Spotify Web API."""

    REFRESH_S = 2  # pages poll every 500ms and extrapolate; Spotify would rate-limit that

    def __init__(self) -> None:
        self._last: NowPlaying | None = None
        self._next_at = 0.0
        self._lock = asyncio.Lock()  # several open pages share one request

    async def now_playing(self) -> NowPlaying:
        async with self._lock:
            if self._last is None or time.time() >= self._next_at:
                try:
                    self._last = await spotify_api.now_playing() or {
                        "state": "error",
                        "error": (
                            "Not logged in to Spotify; open /spotify/login"
                            if spotify_api.enabled()
                            else "Set SPOTIFY_CLIENT_ID in .env, then open /spotify/login"
                        ),
                    }
                    self._next_at = time.time() + self.REFRESH_S
                except spotify_api.RateLimited as e:
                    self._next_at = time.time() + e.retry_after
                    self._last = self._last or {"state": "error", "error": str(e)}
            return self._last

    async def seek(self, position_ms: int) -> None:
        await spotify_api.seek(position_ms)
        # Spotify takes a moment to report the new position; until it does, trust the seek
        if self._last and "position_ms" in self._last:
            self._last = {
                **self._last,
                "position_ms": position_ms,
                "sampled_at": time.time() * 1000,
            }
            self._next_at = time.time() + self.REFRESH_S


class MockPlayer:
    """A fake 60-second track that loops, for testing without Spotify."""

    DURATION_MS = 60_000

    def __init__(self) -> None:
        self._start = time.time()

    async def now_playing(self) -> NowPlaying:
        now = time.time()
        pos = int((now - self._start) * 1000) % self.DURATION_MS
        return {
            "state": "playing",
            "is_ad": False,
            "track": {
                "id": "mock:track:1",
                "name": "La Ciudad Se Apaga",
                "artist": "Demo Artist",
                "album": "Demo Album",
                "duration_ms": self.DURATION_MS,
                "artwork_url": None,
            },
            "position_ms": pos,
            "sampled_at": now * 1000,
        }

    async def seek(self, position_ms: int) -> None:
        self._start = time.time() - position_ms / 1000
