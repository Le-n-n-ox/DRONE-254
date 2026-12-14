"""Configuration.

Re-implements the tiny .env parser from the original server.js so the new backend
reads the same .env.txt / .env files (and never the other way round in a surprising way).

Rules (matching the Node original):
  * lines are ``KEY=VALUE``; the key is ``[A-Z0-9_]+``
  * empty values are ignored entirely
  * one pair of surrounding quotes is stripped
  * ``.env.txt`` is read first and ``.env`` overrides it
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CACHE_DIR = ROOT / "audio-cache"
MPEZA_CONFIG_PATH = ROOT / "mpesa-prompt" / "config.json"
FRONTEND_DIST = ROOT / "frontend" / "dist"
VOICE_LINES_PATH = ROOT / "frontend" / "src" / "voice" / "voiceLines.json"

DEFAULT_VOICE = "JBFqnCBsd6RMkjVDRZzb"
DEFAULT_TTS_MODEL = "eleven_v3"

_ENV_LINE = re.compile(r"^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$")


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse one dotenv-style file. Missing files yield an empty mapping."""
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        match = _ENV_LINE.match(line)
        if not match:
            continue
        key, value = match.group(1), match.group(2)
        if not value:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key] = value
    return values


def load_env() -> dict[str, str]:
    """Load .env.txt then .env; later files win."""
    env: dict[str, str] = {}
    for path in (ROOT / ".env.txt", ROOT / ".env"):
        env.update(parse_env_file(path))
    return env


_ENV = load_env()

ELEVENLABS_API_KEY = _ENV.get("ELEVENLABS_API_KEY", "")
ELEVENLABS_VOICE_ID = _ENV.get("ELEVENLABS_VOICE_ID", "")
TTS_MODEL = _ENV.get("ELEVENLABS_MODEL_ID") or DEFAULT_TTS_MODEL
VOICE = ELEVENLABS_VOICE_ID or DEFAULT_VOICE
HAS_KEY = bool(ELEVENLABS_API_KEY)

if not HAS_KEY:
    logging.getLogger(__name__).warning(
        "ELEVENLABS_API_KEY missing in .env.txt - voice will fall back to the browser"
    )

CACHE_DIR.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# NVIDIA assistant (server-side only; the key never reaches the browser)
# ---------------------------------------------------------------------------
NVIDIA_API_KEY = _ENV.get("NVIDIA_API_KEY", "")
NVIDIA_BASE_URL = _ENV.get("NVIDIA_BASE_URL", "")
NVIDIA_MODEL_ID = _ENV.get("NVIDIA_MODEL_ID", "")
NVIDIA_MAX_CALLS_PER_HOUR = int(_ENV.get("NVIDIA_MAX_CALLS_PER_HOUR", "30") or 30)


def nvidia_settings() -> tuple[str, str, str, int]:
    """Re-read the NVIDIA settings on every call (no caching of secrets)."""
    env = load_env()
    try:
        cap = int(env.get("NVIDIA_MAX_CALLS_PER_HOUR", "30") or 30)
    except ValueError:
        cap = 30
    return (
        env.get("NVIDIA_API_KEY", ""),
        env.get("NVIDIA_BASE_URL", "").rstrip("/"),
        env.get("NVIDIA_MODEL_ID", ""),
        max(0, cap),
    )


def nvidia_key_configured() -> bool:
    """True when a key is present. /api/status exposes only this boolean."""
    return bool(nvidia_settings()[0])


def preload_enabled() -> bool:
    """Startup preload is on by default; tests/CI can disable it with DRONE254_PRELOAD=0."""
    return os.environ.get("DRONE254_PRELOAD", "1") != "0"


def extra_origins() -> set[str]:
    """Extra browser origins allowed to call the API.

    Read from ``DRONE254_EXTRA_ORIGINS`` (comma-separated, e.g. a phone on the
    home network for testing).  Empty by default.  Re-read on every call, like
    the NVIDIA settings, so no restart is needed.  The server itself still
    binds to 127.0.0.1 only.
    """
    raw = os.environ.get("DRONE254_EXTRA_ORIGINS", "") or load_env().get("DRONE254_EXTRA_ORIGINS", "")
    return {part.strip() for part in raw.split(",") if part.strip()}