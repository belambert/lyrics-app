"""Reads what Spotify is playing.

SpotifyPlayer talks to the Spotify desktop app on macOS through AppleScript
(no API keys or login). MockPlayer fakes a looping track so you can work on the
UI without Spotify (set LYRICS_MOCK=1).
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

SEP = "\x1f"  # ASCII unit separator: safe to split on, never in track names

NOW_PLAYING_SCRIPT = """
if application "Spotify" is running then
	tell application "Spotify"
		set pstate to player state as string
		if pstate is "stopped" then return "STOPPED"
		set t to current track
		set art to ""
		try
			set art to artwork url of t
		end try
		set sep to (character id 31)
		return (id of t) & sep & (name of t) & sep & (artist of t) & sep & (album of t) & sep & ((duration of t) as string) & sep & ((player position) as string) & sep & pstate & sep & art
	end tell
else
	return "NOT_RUNNING"
end if
"""


def _num(s: str) -> float:
    # AppleScript formats numbers using the system locale (e.g. "12,5" in some regions)
    return float(s.strip().replace(",", "."))


async def _osascript(script: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        "osascript", "-e", script,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout=5)
    if proc.returncode != 0:
        raise RuntimeError(err.decode().strip() or "osascript failed")
    return out.decode().strip()


class SpotifyPlayer:
    async def now_playing(self) -> dict[str, Any]:
        started = time.time()
        try:
            out = await _osascript(NOW_PLAYING_SCRIPT)
        except Exception as e:  # permission denied, Spotify hung, etc.
            return {"state": "error", "error": str(e)}
        sampled_at = (started + time.time()) / 2 * 1000  # best guess of when position was read

        if out == "NOT_RUNNING":
            return {"state": "not_running"}
        if out == "STOPPED":
            return {"state": "stopped"}

        parts = out.split(SEP)
        if len(parts) < 7:
            return {"state": "error", "error": f"Unexpected AppleScript output: {out[:200]}"}
        track_id, name, artist, album, duration, position, state = parts[:7]
        artwork = parts[7] if len(parts) > 7 else ""

        duration_ms = _num(duration)
        if duration_ms < 10_000:  # very old Spotify builds report seconds
            duration_ms *= 1000

        return {
            "state": state,  # "playing" | "paused"
            "is_ad": track_id.startswith("spotify:ad:"),
            "track": {
                "id": track_id,
                "name": name,
                "artist": artist,
                "album": album,
                "duration_ms": int(duration_ms),
                "artwork_url": artwork or None,
            },
            "position_ms": int(_num(position) * 1000),
            "sampled_at": sampled_at,
        }

    async def seek(self, position_ms: int) -> None:
        secs = max(0.0, position_ms / 1000)
        await _osascript(f'tell application "Spotify" to set player position to {secs:.3f}')


class MockPlayer:
    """A fake 60-second track that loops, for testing without Spotify."""

    DURATION_MS = 60_000

    def __init__(self) -> None:
        self._start = time.time()

    async def now_playing(self) -> dict[str, Any]:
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
