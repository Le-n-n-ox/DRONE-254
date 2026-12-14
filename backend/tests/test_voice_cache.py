from __future__ import annotations

import hashlib
import json

from app import config, elevenlabs


def _walk(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)
    else:
        yield value


def test_voice_lines_json_has_60_fixed_lines_and_are_cached() -> None:
    path = config.ROOT / "frontend" / "src" / "voice" / "voiceLines.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    texts = [t for t in _walk(data) if isinstance(t, str) and "{" not in t]

    # 54 game lines plus the 6 fixed mission lines from round-2 step 6
    # (mission_start/pause/resume/stop/home/fail; done/early carry {cov}).
    assert len(texts) == 60

    missing = [
        t
        for t in texts
        if not (config.ROOT / "audio-cache" / elevenlabs.tts_filename(t)).is_file()
    ]
    assert missing == []


def test_tts_filename_uses_default_voice_and_model() -> None:
    text = "Habari ya leo."
    digest = hashlib.sha1(
        f"{config.DEFAULT_VOICE}|{config.DEFAULT_TTS_MODEL}|{text}".encode("utf-8")
    ).hexdigest()[:16]
    assert elevenlabs.tts_filename(text) == f"tts_{digest}.mp3"