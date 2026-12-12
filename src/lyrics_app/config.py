"""App settings, read once from the environment and `.env` at startup."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

USER_AGENT = "lyrics-app/0.1 (personal project)"  # sent with every request; LRCLIB asks for one
PROJECT_DIR = Path(__file__).resolve().parents[2]  # repo root (holds .env and cache/)


@dataclass(frozen=True)
class Settings:
    mock: bool = False
    host: str = "127.0.0.1"  # 0.0.0.0 lets other devices on your network connect
    port: int = 5972  # LYRC on a phone keypad
    cache_dir: Path = PROJECT_DIR / "cache"
    password: str = ""
    public_url: str = ""  # e.g. https://lyrics.fly.dev when hosted
    open_browser: bool = True
    spotify_client_id: str = ""
    openrouter_api_key: str = ""
    openrouter_model: str = "z-ai/glm-5.3"
    target_language: str = "English"
    debug: bool = False  # shows the lookup panel and translation debugging details on the page
    flag_email: str = ""  # where ⚑ Flag reports go; with resend_api_key, shows the button
    resend_api_key: str = ""
    # Resend's shared test sender, which only delivers to the account's own address
    flag_from: str = "Lyrics <onboarding@resend.dev>"

    @property
    def can_flag(self) -> bool:
        return bool(self.flag_email and self.resend_api_key)

    @property
    def base_url(self) -> str:
        # Spotify accepts plain http only on a loopback IP; anything else needs https
        return self.public_url or f"http://127.0.0.1:{self.port}"

    @property
    def redirect_uri(self) -> str:
        return f"{self.base_url}/spotify/callback"

    @classmethod
    def from_env(cls, env: Mapping[str, str | None]) -> Settings:
        d = cls()

        def get(key: str, default: object) -> str:
            return env.get(key) or str(default)  # unset and empty both mean the default

        return cls(
            mock=env.get("LYRICS_MOCK") == "1",
            host=get("HOST", d.host),
            port=int(get("PORT", d.port)),
            cache_dir=Path(get("CACHE_DIR", d.cache_dir)),
            password=get("PASSWORD", ""),
            public_url=get("PUBLIC_URL", "").rstrip("/"),
            open_browser=env.get("NO_BROWSER") != "1",
            spotify_client_id=get("SPOTIFY_CLIENT_ID", "").strip(),
            openrouter_api_key=get("OPENROUTER_API_KEY", ""),
            openrouter_model=get("OPENROUTER_MODEL", d.openrouter_model),
            target_language=get("TARGET_LANGUAGE", d.target_language),
            debug=env.get("DEBUG") == "1",
            flag_email=get("FLAG_EMAIL", "").strip(),
            resend_api_key=get("RESEND_API_KEY", "").strip(),
            flag_from=get("FLAG_FROM", d.flag_from).strip(),
        )


def load() -> Settings:
    """Settings from the environment, falling back to `.env` (the environment wins)."""
    s = Settings.from_env({**dotenv_values(PROJECT_DIR / ".env"), **os.environ})
    if s.public_url and not s.password:
        raise SystemExit(
            "Set PASSWORD when PUBLIC_URL is set, or anyone can use your Spotify and API key"
        )
    return s
