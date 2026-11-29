"""Mock mode (LYRICS_MOCK=1): a fake player plus original placeholder lyrics and translation."""

from __future__ import annotations

import time

from .models import NowPlaying, TranslationResult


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


LRC = """\
[00:02.00]La ciudad se apaga lentamente
[00:06.50]y las farolas cuentan lo que callo
[00:11.00]camino sola por la avenida
[00:15.50]con tu nombre guardado en el bolsillo
[00:20.00]
[00:22.00]Ay, la noche no tiene prisa
[00:26.50]el café se enfría sobre la mesa
[00:31.00]si mañana vuelves con la brisa
[00:35.50]dejaré la puerta entreabierta
[00:40.00]
[00:42.00]La ciudad se apaga lentamente
[00:46.50]y yo aprendo a esperar
[00:51.00]
"""

TRANSLATION: TranslationResult = {
    "language_code": "es",
    "language_name": "Spanish",
    "is_target_language": False,
    "translations": [
        "The city slowly goes dark",
        "and the streetlights tell what I keep quiet",
        "I walk alone down the avenue",
        "with your name tucked in my pocket",
        "",
        "Oh, the night is in no hurry",
        "the coffee goes cold on the table",
        "if you come back tomorrow with the breeze",
        "I'll leave the door ajar",
        "",
        "The city slowly goes dark",
        "and I'm learning how to wait",
        "",
    ],
    "romanized": None,
    "model": "mock",
}
