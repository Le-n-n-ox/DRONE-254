from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import config, elevenlabs
from app.main import app


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setenv("DRONE254_PRELOAD", "0")
    monkeypatch.setattr(config, "HAS_KEY", True)
    with TestClient(app) as test_client:
        yield test_client


def test_status(client) -> None:
    response = client.get("/api/status")
    assert response.status_code == 200
    assert isinstance(response.json()["eleven"], bool)


def test_sfx_is_served_from_cache(client) -> None:
    response = client.get("/api/sfx", params={"name": "hum"})
    expected = (config.ROOT / "audio-cache" / "sfx_hum.mp3").read_bytes()

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mpeg"
    assert response.headers["cache-control"] == "max-age=86400"
    assert response.content == expected


def test_unknown_sfx(client) -> None:
    response = client.get("/api/sfx", params={"name": "nope"})
    assert response.status_code == 404
    assert response.text == "unknown sfx"


def test_tts_empty_text(client) -> None:
    response = client.get("/api/tts", params={"text": "   "})
    assert response.status_code == 400
    assert response.text == "bad text"


def test_tts_too_long(client) -> None:
    response = client.get("/api/tts", params={"text": "a" * 401})
    assert response.status_code == 400


async def test_tts_exactly_400_chars_is_allowed(client, monkeypatch) -> None:
    async def fake_tts(text: str) -> bytes:
        assert len(text) == 400
        return b"ID3"

    monkeypatch.setattr(elevenlabs, "tts", fake_tts)
    response = client.get("/api/tts", params={"text": "a" * 400})
    assert response.status_code == 200
    assert response.content == b"ID3"


def test_tts_cached_line_matches_node_hash(client) -> None:
    text = "Tayari! Mmea umetibiwa."
    response = client.get("/api/tts", params={"text": text})
    expected = (config.ROOT / "audio-cache" / elevenlabs.tts_filename(text)).read_bytes()

    assert response.status_code == 200
    assert response.content == expected


def test_tts_no_key(client, monkeypatch) -> None:
    monkeypatch.setattr(config, "HAS_KEY", False)
    response = client.get("/api/tts", params={"text": "hello"})
    assert response.status_code == 503
    assert response.text == "no key"


def test_static_index_and_asset(client, tmp_path, monkeypatch) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<h1>hello</h1>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    monkeypatch.setattr(config, "FRONTEND_DIST", dist)

    index = client.get("/")
    assert index.status_code == 200
    assert index.text == "<h1>hello</h1>"

    asset = client.get("/assets/app.js")
    assert asset.status_code == 200
    assert asset.text == "console.log(1)"


@pytest.mark.parametrize(
    "path",
    [
        "/.env.txt",
        "/mpesa-prompt/config.json",
        "/audio-cache/sfx_hum.mp3",
        "/../server.js",
        "/%2e%2e/server.js",
        "/backend/app/main.py",
        "/.venv/pyvenv.cfg",
        "/frontend/dist/../.env.txt",
    ],
)
def test_static_guard_blocks_dangerous_paths(client, path: str) -> None:
    assert client.get(path).status_code == 404


def test_static_guard_resolves_inside_dist(tmp_path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "ok.txt").write_text("ok", encoding="utf-8")

    from app.security import resolve_static

    assert resolve_static(dist, "/ok.txt") == (dist / "ok.txt").resolve()
    assert resolve_static(dist, "/../etc/passwd") is None
    assert resolve_static(dist, "/.env") is None
    assert resolve_static(dist, "/config.json") is None


def test_origin_forbidden(client) -> None:
    response = client.get("/api/status", headers={"Origin": "http://evil.example"})
    assert response.status_code == 403
    assert response.text == "forbidden"


def test_origin_null_allowed(client) -> None:
    response = client.get("/api/status", headers={"Origin": "null"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "null"


def test_origin_vite_dev_allowed(client) -> None:
    response = client.get(
        "/api/status", headers={"Origin": "http://localhost:5173"}
    )
    assert response.status_code == 200