import asyncio
import json

import httpx
import pytest

from lyrics_app import translate
from lyrics_app.config import Settings

KEYED = Settings(openrouter_api_key="test")


def fake_openrouter(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(
        translate.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(handler), **kw),
    )


def upper_casing(req: httpx.Request) -> httpx.Response:
    """Translates by upper-casing each numbered line."""
    body = json.loads(req.content)
    prompt = body["messages"][1]["content"]
    lines = [l.split(". ", 1)[1] for l in prompt.splitlines() if l[:1].isdigit()]
    reply = {"language_code": "es", "translations": [l.upper() for l in lines], "romanized": None}
    msg = {"content": json.dumps(reply)}
    return httpx.Response(200, json={"model": body["model"], "choices": [{"message": msg}]})


def test_no_key_means_no_backend():
    assert translate.backend(Settings()) is None
    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
        asyncio.run(translate.translate_lines(["hola"], "Song", "Artist", Settings()))


def test_openrouter_translation_keeps_blank_lines(monkeypatch):
    fake_openrouter(monkeypatch, upper_casing)
    out = asyncio.run(translate.translate_lines(["hola", "", "adiós"], "Song", "Artist", KEYED))
    assert out["translations"] == ["HOLA", "", "ADIÓS"]
    assert out["model"] == KEYED.openrouter_model


def test_openrouter_limits_reasoning(monkeypatch):
    sent = {}

    def handler(req: httpx.Request) -> httpx.Response:
        sent.update(json.loads(req.content))
        return upper_casing(req)

    fake_openrouter(monkeypatch, handler)
    asyncio.run(translate.translate_lines(["hola"], "Song", "Artist", KEYED))
    assert sent["reasoning"] == {"effort": "low"}


def test_unusable_replies_are_recorded(monkeypatch):
    msg = {"message": {"content": "sorry, no"}, "finish_reason": "length"}
    fake_openrouter(monkeypatch, lambda req: httpx.Response(200, json={"choices": [msg]}))
    attempts: list[dict] = []
    with pytest.raises(ValueError, match="usable translation"):
        asyncio.run(translate.translate_lines(["hola"], "Song", "Artist", KEYED, attempts))
    assert len(attempts) == 2
    assert attempts[0]["problem"] == "Bad JSON: No JSON in model response"
    assert attempts[0]["response"] == "sorry, no"
    assert attempts[0]["finish_reason"] == "length"


def test_wrong_line_count_is_recorded(monkeypatch):
    msg = {"message": {"content": '{"translations": ["a", "b"]}'}}
    fake_openrouter(monkeypatch, lambda req: httpx.Response(200, json={"choices": [msg]}))
    attempts: list[dict] = []
    with pytest.raises(ValueError):
        asyncio.run(translate.translate_lines(["hola"], "Song", "Artist", KEYED, attempts))
    assert attempts[1]["problem"] == "Got 2 translations for 1 lines"


def test_failed_calls_are_recorded(monkeypatch):
    fake_openrouter(
        monkeypatch, lambda req: httpx.Response(402, json={"error": {"message": "No credits"}})
    )
    attempts: list[dict] = []
    with pytest.raises(RuntimeError, match="No credits"):
        asyncio.run(translate.translate_lines(["hola"], "Song", "Artist", KEYED, attempts))
    assert len(attempts) == 1
    assert attempts[0]["problem"] == "The model call failed"
    assert attempts[0]["seconds"] >= 0


def test_openrouter_errors_are_reported(monkeypatch):
    fake_openrouter(
        monkeypatch, lambda req: httpx.Response(402, json={"error": {"message": "No credits"}})
    )
    with pytest.raises(RuntimeError, match="No credits"):
        asyncio.run(translate._call_openrouter("hi", KEYED))
