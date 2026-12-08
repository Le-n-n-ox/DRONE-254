"""ElevenLabs text-to-speech and sound effects with a disk cache.

The cache file names are byte-for-byte compatible with the original server.js:

    tts_<sha1(voice + "|" + model + "|" + text)[:16]>.mp3
    sfx_<name>.mp3

Every clip the game needs is already in audio-cache/, so the startup preload makes
zero upstream calls and no credits are spent.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from . import config

log = logging.getLogger("drone254.elevenlabs")

TTS_OUTPUT_FORMAT = "mp3_44100_128"
SFX_MODEL = "eleven_text_to_sound_v2"

SFX: dict[str, dict[str, Any]] = {
    "hum": {
        "text": "Agricultural quadcopter drone, four propellers hovering, steady smooth buzzing hum, close up, continuous",
        "dur": 6,
        "loop": True,
    },
    "spray": {
        "text": "Pressurized crop sprayer nozzles hissing fine liquid mist, steady continuous spray",
        "dur": 4,
        "loop": True,
    },
    "tractor": {
        "text": "Old diesel farm tractor engine idling and chugging, steady continuous rumble",
        "dur": 6,
        "loop": True,
    },
    "ping": {
        "text": "Short friendly electronic scanner detection beep, clean UI notification",
        "dur": 0.6,
        "loop": False,
    },
    "chime": {
        "text": "Short pleasant success chime, two bright rising notes",
        "dur": 1.2,
        "loop": False,
    },
    "mode": {
        "text": "Short sci-fi interface switch blip, soft",
        "dur": 0.5,
        "loop": False,
    },
}


class ElevenLabsError(Exception):
    """ElevenLabs returned a non-2xx response."""


def tts_filename(text: str) -> str:
    digest = hashlib.sha1(
        f"{config.VOICE}|{config.TTS_MODEL}|{text}".encode("utf-8")
    ).hexdigest()[:16]
    return f"tts_{digest}.mp3"


def sfx_filename(name: str) -> str:
    return f"sfx_{name}.mp3"


_client: httpx.AsyncClient | None = None


def get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=120.0)
    return _client


async def close_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


async def _post(url: str, body: dict[str, Any]) -> bytes:
    response = await get_client().post(
        f"https://api.elevenlabs.io{url}",
        headers={
            "xi-api-key": config.ELEVENLABS_API_KEY,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        },
        json=body,
    )
    if not response.is_success:
        raise ElevenLabsError(f"ElevenLabs {response.status_code}: {response.text[:300]}")
    return await response.aread()


async def synthesize_tts(text: str) -> bytes:
    url = f"/v1/text-to-speech/{config.VOICE}?output_format={TTS_OUTPUT_FORMAT}"
    return await _post(url, {"text": text, "model_id": config.TTS_MODEL})


async def synthesize_sfx(name: str) -> bytes:
    spec = SFX[name]
    base: dict[str, Any] = {
        "text": spec["text"],
        "duration_seconds": spec["dur"],
        "prompt_influence": 0.5,
    }
    try:
        return await _post(
            "/v1/sound-generation",
            {**base, "loop": bool(spec["loop"]), "model_id": SFX_MODEL},
        )
    except ElevenLabsError as exc:
        log.warning("sfx retry without loop: %s", exc)
        return await _post("/v1/sound-generation", base)


class AudioCache:
    """Disk cache with in-flight de-duplication per file name."""

    def __init__(self) -> None:
        self._pending: dict[str, asyncio.Task[bytes]] = {}

    async def get(self, filename: str, factory: Callable[[], Awaitable[bytes]]) -> bytes:
        path = config.CACHE_DIR / filename
        if path.exists():
            return path.read_bytes()

        task = self._pending.get(filename)
        if task is None:
            task = asyncio.ensure_future(self._load(path, factory))
            self._pending[filename] = task

            def remove(_done: asyncio.Task[bytes], key: str = filename) -> None:
                self._pending.pop(key, None)

            task.add_done_callback(remove)
        return await task

    async def _load(self, path: Path, factory: Callable[[], Awaitable[bytes]]) -> bytes:
        data = await factory()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        return data


_cache = AudioCache()


async def tts(text: str) -> bytes:
    return await _cache.get(tts_filename(text), lambda: synthesize_tts(text))


async def sfx(name: str) -> bytes:
    if name not in SFX:
        raise KeyError(name)
    return await _cache.get(sfx_filename(name), lambda: synthesize_sfx(name))


async def preload() -> None:
    """Fetch every SFX and every fixed voice line that is not cached yet.

    Runs in the background during startup; already-cached clips cost nothing.
    """
    if not config.HAS_KEY or not config.preload_enabled():
        return

    def make_job(kind: str, value: str) -> Callable[[], Awaitable[bytes]]:
        async def job() -> bytes:
            if kind == "sfx":
                return await sfx(value)
            return await tts(value)

        return job

    jobs: list[tuple[str, Callable[[], Awaitable[bytes]]]] = [
        (name, make_job("sfx", name)) for name in SFX
    ]

    try:
        raw = json.loads(config.VOICE_LINES_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("preload: could not read voice lines: %s", exc)
        raw = {}

    for value in raw.values():
        texts = value if isinstance(value, list) else [value]
        for text in texts:
            if not isinstance(text, str) or "{" in text:
                continue
            jobs.append(("tts", make_job("tts", text)))

    done = 0
    failed = 0
    total = len(jobs)
    for kind, job in jobs:
        try:
            await job()
            done += 1
        except Exception as exc:  # noqa: BLE001 - preload must never crash the app
            failed += 1
            log.warning("preload %s failed: %s", kind, str(exc)[:120])

    suffix = f" ({failed} failed - will retry next start)" if failed else ""
    log.info("Voices ready: %d/%d clips cached%s", done, total, suffix)