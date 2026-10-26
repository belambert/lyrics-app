import asyncio
import time

import pytest

from lyrics_app import spotify_api
from lyrics_app.player import WebApiPlayer


@pytest.fixture
def api(monkeypatch):
    """Fake Spotify: counts calls, and rate-limits the ones listed in `limited`."""
    state = {"calls": 0, "limited": set()}

    async def now_playing():
        state["calls"] += 1
        if state["calls"] in state["limited"]:
            raise spotify_api.RateLimited(60)
        return {"state": "playing", "position_ms": 1000, "sampled_at": time.time() * 1000}

    async def seek(position_ms):
        pass

    monkeypatch.setattr(spotify_api, "now_playing", now_playing)
    monkeypatch.setattr(spotify_api, "seek", seek)
    return state


def test_pages_share_one_request(api):
    async def run():
        p = WebApiPlayer()
        await asyncio.gather(*(p.now_playing() for _ in range(5)))

    asyncio.run(run())
    assert api["calls"] == 1


def test_rate_limit_keeps_last_sample_and_backs_off(api):
    api["limited"] = {2}

    async def run():
        p = WebApiPlayer()
        p.REFRESH_S = 0
        await p.now_playing()
        assert (await p.now_playing())["position_ms"] == 1000  # limited, served from cache
        await p.now_playing()  # still inside Retry-After

    asyncio.run(run())
    assert api["calls"] == 2


def test_seek_updates_position_right_away(api):
    async def run():
        p = WebApiPlayer()
        await p.now_playing()
        await p.seek(5000)
        return await p.now_playing()

    assert asyncio.run(run())["position_ms"] == 5000
    assert api["calls"] == 1
