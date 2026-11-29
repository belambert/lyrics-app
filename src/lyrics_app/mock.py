"""Original placeholder lyrics and translation for mock mode (LYRICS_MOCK=1)."""

from __future__ import annotations

from .models import TranslationResult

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
