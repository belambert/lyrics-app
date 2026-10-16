"""Translates a whole song in one Claude call, keeping lines aligned 1:1."""
from __future__ import annotations

import json
import os
import re
from typing import Any

from anthropic import AsyncAnthropic

MODEL = os.getenv("TRANSLATE_MODEL", "claude-haiku-5-5")
TARGET = os.getenv("TARGET_LANGUAGE", "English")

SYSTEM = (
    "You are a skilled literary translator of song lyrics. You translate meaning, "
    "tone and imagery naturally rather than word-for-word, and you always keep the "
    "exact line structure you are given. You reply with JSON only."
)

PROMPT = """Song: "{title}" by {artist}

Translate each numbered lyric line below into natural {target}.

Lines:
{numbered}

Reply with ONLY a JSON object, no markdown fences:
{{
  "language_code": "<ISO 639-1 code of the song's main language>",
  "language_name": "<that language's English name>",
  "is_target_language": <true if the song is already mostly in {target}>,
  "translations": [<exactly {n} strings, one per numbered line, same order>],
  "romanized": <null, OR exactly {n} strings romanizing each line if the song uses a non-Latin script such as Japanese, Korean, Chinese, Cyrillic, Arabic, Hebrew, Greek, Thai or Devanagari>
}}

Rules:
- Never merge, split, skip or reorder lines. Line i of your output must translate line i of the input.
- Keep the song's register (slang stays casual, poetic stays poetic). Use context from the whole song.
- Lines already in {target} (or untranslatable vocalizations like "oh oh") are copied unchanged.
"""


def available() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY"))


def _extract_json(text: str) -> dict[str, Any]:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("No JSON in model response")
    return json.loads(text[start : end + 1])


def _fit(items: Any, n: int) -> list[str]:
    items = [str(x) if x is not None else "" for x in (items or [])]
    return (items + [""] * n)[:n]


async def translate_lines(lines: list[str], title: str, artist: str) -> dict[str, Any]:
    """`lines` are all lyric lines (may include blanks). Returns arrays aligned to `lines`."""
    idx = [i for i, l in enumerate(lines) if l.strip()]  # only send non-empty lines
    src = [lines[i] for i in idx]
    numbered = "\n".join(f"{k + 1}. {l}" for k, l in enumerate(src))

    client = AsyncAnthropic()
    msg = await client.messages.create(
        model=MODEL,
        max_tokens=8000,
        system=SYSTEM,
        messages=[{"role": "user", "content": PROMPT.format(
            title=title, artist=artist, target=TARGET, numbered=numbered, n=len(src))}],
    )
    data = _extract_json("".join(b.text for b in msg.content if b.type == "text"))

    trans, roman = [""] * len(lines), None
    for k, t in zip(idx, _fit(data.get("translations"), len(src))):
        trans[k] = t
    if data.get("romanized"):
        roman = [""] * len(lines)
        for k, r in zip(idx, _fit(data["romanized"], len(src))):
            roman[k] = r

    return {
        "language_code": data.get("language_code"),
        "language_name": data.get("language_name"),
        "is_target_language": bool(data.get("is_target_language")),
        "target_language": TARGET,
        "translations": trans,
        "romanized": roman,
        "model": MODEL,
    }
