"""Translates a whole song in one model call, keeping lines aligned 1:1.

Two ways to reach a model (TRANSLATE_BACKEND):
  openrouter  OpenRouter with OPENROUTER_API_KEY, any model it hosts
  claude-cli  Runs your installed Claude Code (`claude -p`), so it uses whatever
              you're logged in with there, e.g. your Claude Pro/Max subscription.
  auto        the first of those that's configured, in that order
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from string import Template
from typing import Any

import httpx

BACKEND = os.getenv("TRANSLATE_BACKEND", "auto").strip().lower()
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "z-ai/glm-5.3")
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
CLI_MODEL = os.getenv("CLAUDE_CLI_MODEL", "haiku")  # Claude Code model alias or full ID
CLAUDE_BIN = os.getenv("CLAUDE_BIN", "claude")
TARGET = os.getenv("TARGET_LANGUAGE", "English")
MAX_DEBUG_CHARS = 4000  # of each raw model reply kept for the debugging panel

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"
SYSTEM = (PROMPTS_DIR / "system.txt").read_text().strip()
PROMPT = Template((PROMPTS_DIR / "translate.txt").read_text())  # $placeholders, see translate_lines


# ------------------------------------------------------------ backend selection


def _claude_path() -> str | None:
    return shutil.which(CLAUDE_BIN)


def backend() -> str | None:
    """Which backend will be used, or None if nothing is configured."""
    ready = {
        "openrouter": bool(os.getenv("OPENROUTER_API_KEY")),
        "claude-cli": bool(_claude_path()),
    }
    if BACKEND in ("claude", "cli"):
        return "claude-cli" if ready["claude-cli"] else None
    if BACKEND in ready:
        return BACKEND if ready[BACKEND] else None
    return next((b for b, ok in ready.items() if ok), None)


def available() -> bool:
    return backend() is not None


def describe() -> dict[str, str | None]:
    """The backend and model that translations are configured to use."""
    which = backend()
    model = {"openrouter": OPENROUTER_MODEL, "claude-cli": f"claude-cli:{CLI_MODEL}"}.get(
        which or ""
    )
    return {"backend": which, "model": model, "target": TARGET}


def unavailable_reason() -> str:
    if BACKEND == "openrouter":
        return "TRANSLATE_BACKEND=openrouter but OPENROUTER_API_KEY isn't set in .env."
    if BACKEND in ("claude-cli", "claude", "cli"):
        return f"Couldn't find Claude Code (`{CLAUDE_BIN}`) on your PATH."
    return "Add OPENROUTER_API_KEY to .env, or install Claude Code and log in."


# ------------------------------------------------------------ backends


async def _call_openrouter(prompt: str) -> tuple[str, str, str | None]:
    async with httpx.AsyncClient(timeout=180) as client:
        r = await client.post(
            OPENROUTER_URL,
            headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"},
            json={
                "model": OPENROUTER_MODEL,
                "max_tokens": 8000,
                # reasoning counts against max_tokens and can use it all, leaving no reply
                "reasoning": {"effort": "low"},
                "messages": [
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": prompt},
                ],
            },
        )
    data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.is_error or "error" in data:
        detail = (data.get("error") or {}).get("message") or r.text
        raise RuntimeError(f"OpenRouter: {detail[:300]}")
    choice = data["choices"][0]
    content = choice["message"].get("content") or ""
    return content, data.get("model", OPENROUTER_MODEL), choice.get("finish_reason")


async def _call_claude_cli(prompt: str) -> tuple[str, str, str | None]:
    """One tool-free `claude -p` call using your own Claude Code login."""
    cmd = [
        _claude_path() or CLAUDE_BIN,
        "-p",
        "--model",
        CLI_MODEL,
        "--output-format",
        "json",
        "--system-prompt",
        SYSTEM,
        "--tools",
        "",  # pure text completion, no tool use
        "--setting-sources",
        "user",  # ignore any project CLAUDE.md / settings
        "--strict-mcp-config",  # don't start MCP servers
    ]
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)  # make Claude Code use your login, not a stray key

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=tempfile.gettempdir(),  # neutral folder, so no project context is picked up
        env=env,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(prompt.encode()), timeout=180)
    except asyncio.TimeoutError:
        proc.kill()
        raise RuntimeError("Claude Code took too long to respond")

    stdout, stderr = out.decode(errors="replace").strip(), err.decode(errors="replace").strip()
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        data = None

    if proc.returncode != 0 or not isinstance(data, dict) or data.get("is_error"):
        detail = (data or {}).get("result") if isinstance(data, dict) else None
        detail = detail or stderr or stdout or f"exit code {proc.returncode}"
        hint = " (Run `claude` in a terminal and log in first.)" if "log" in detail.lower() else ""
        raise RuntimeError(f"Claude Code: {detail[:300]}{hint}")
    return str(data.get("result", "")), f"claude-cli:{CLI_MODEL}", data.get("stop_reason")


CALLS = {"openrouter": _call_openrouter, "claude-cli": _call_claude_cli}


# ------------------------------------------------------------ translation


def _extract_json(text: str) -> dict[str, Any]:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("No JSON in model response")
    return json.loads(text[start : end + 1])


def _parse(text: str, n: int) -> tuple[dict[str, Any], str | None]:
    """The model's reply as JSON, and what makes it unusable (None if it's fine)."""
    try:
        data = _extract_json(text)
    except ValueError as ex:  # no JSON, or invalid JSON
        return {}, f"Bad JSON: {ex}"
    raw = data.get("translations")
    if not isinstance(raw, list):
        return data, "Reply has no list of translations"
    if len(raw) != n:
        return data, f"Got {len(raw)} translations for {n} lines"
    if not any(str(t).strip() for t in raw):
        return data, "All translations are empty"
    return data, None


def _fit(items: Any, n: int) -> list[str]:
    items = [str(x) if x is not None else "" for x in (items or [])]
    return (items + [""] * n)[:n]


async def translate_lines(
    lines: list[str], title: str, artist: str, attempts: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Returns arrays aligned to `lines` (which may include blanks).

    `attempts` collects a record of each model call, so it's still there if this raises.
    """
    attempts = [] if attempts is None else attempts
    which = backend()
    if which is None:
        raise RuntimeError(unavailable_reason())

    idx = [i for i, l in enumerate(lines) if l.strip()]  # only send non-empty lines
    src = [lines[i] for i in idx]
    numbered = "\n".join(f"{k + 1}. {l}" for k, l in enumerate(src))
    prompt = PROMPT.substitute(
        title=title, artist=artist, target=TARGET, numbered=numbered, n=len(src)
    )

    data: dict[str, Any] = {}
    for _ in range(2):  # models occasionally reply with JSON that's empty or the wrong length
        attempt: dict[str, Any] = {"problem": "The model call failed", "response": ""}
        attempts.append(attempt)
        start = time.monotonic()
        try:
            text, model, attempt["finish_reason"] = await CALLS[which](prompt)
        finally:  # a timeout's duration is the clue, so record it on failure too
            attempt["seconds"] = round(time.monotonic() - start, 1)
        attempt["response"] = text[:MAX_DEBUG_CHARS]
        data, attempt["problem"] = _parse(text, len(src))
        if attempt["problem"] is None:
            break
    else:
        raise ValueError(f"Model didn't return a usable translation of all {len(src)} lines")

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
        "model": model,
    }
