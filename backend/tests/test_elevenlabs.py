from __future__ import annotations

import asyncio

import httpx
import pytest

from app import config, elevenlabs


def test_tts_hash_matches_cached_file() -> None:
    text = "[excited] Habari yako rafiki! Mimi ni drone yako ya shamba. Niko tayari kupaa!"
    assert elevenlabs.tts_filename(text) == "tts_e34147350d306e87.mp3"
    assert (config.ROOT / "audio-cache" / elevenlabs.tts_filename(text)).is_file()


async def test_in_flight_dedupe(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path)
    calls = 0

    async def fake_post(url: str, body: dict) -> bytes:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return b"AUDIO-DATA"

    monkeypatch.setattr(elevenlabs, "_post", fake_post)

    first, second = await asyncio.gather(
        elevenlabs.tts("Hello there"),
        elevenlabs.tts("Hello there"),
    )

    assert first == second == b"AUDIO-DATA"
    assert calls == 1
    assert (tmp_path / elevenlabs.tts_filename("Hello there")).read_bytes() == b"AUDIO-DATA"


async def test_sfx_retry_without_loop(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path)
    payloads: list[dict] = []

    async def fake_post(url: str, body: dict) -> bytes:
        payloads.append(body)
        if "loop" in body:
            raise elevenlabs.ElevenLabsError("boom")
        return b"SFX-DATA"

    monkeypatch.setattr(elevenlabs, "_post", fake_post)

    data = await elevenlabs.sfx("ping")

    assert data == b"SFX-DATA"
    assert len(payloads) == 2
    assert payloads[0]["loop"] is False
    assert payloads[1] == {
        "text": elevenlabs.SFX["ping"]["text"],
        "duration_seconds": 0.6,
        "prompt_influence": 0.5,
    }


async def test_tts_non_2xx_raises(monkeypatch) -> None:
    text = f"unique uncached text {id(object())}"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="nope")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(elevenlabs, "get_client", lambda: client)
    try:
        with pytest.raises(elevenlabs.ElevenLabsError) as exc:
            await elevenlabs.tts(text)
    finally:
        await client.aclose()

    assert "ElevenLabs 500" in str(exc.value)