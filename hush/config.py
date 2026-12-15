"""Runtime settings, read from environment variables with safe local defaults."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    host: str = "127.0.0.1"  # loopback only: audio and transcripts never leave this machine
    port: int = 8765
    whisper_model: str = "base"  # tiny, base, small, ... (larger is slower on CPU)
    whisper_language: str | None = None  # None lets Whisper detect the language
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = ""  # empty disables the optional language model


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build Settings from HUSH_* environment variables."""
    env = os.environ if env is None else env
    defaults = Settings()
    return Settings(
        host=env.get("HUSH_HOST", defaults.host),
        port=int(env.get("HUSH_PORT", defaults.port)),
        whisper_model=env.get("HUSH_WHISPER_MODEL", defaults.whisper_model),
        whisper_language=env.get("HUSH_WHISPER_LANGUAGE") or None,
        ollama_url=env.get("HUSH_OLLAMA_URL", defaults.ollama_url),
        ollama_model=env.get("HUSH_OLLAMA_MODEL", defaults.ollama_model),
    )
