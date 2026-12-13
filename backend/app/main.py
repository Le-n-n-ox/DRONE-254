"""FastAPI application for the game: port 2540.

Serves the built React app from frontend/dist, the ElevenLabs TTS/SFX API, the
M-Pesa routes, and the standalone M-Pesa page at /pay.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from . import config, elevenlabs, mpesa
from .api import router as mission_api
from .security import install_origin_guard, resolve_static

log = logging.getLogger("drone254")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

AUDIO_HEADERS = {"Content-Type": "audio/mpeg", "Cache-Control": "max-age=86400"}
STK_BAD_PHONE = "That doesn't look like a Safaricom number (e.g. 0712345678)"


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    preload_task: asyncio.Task[None] | None = None
    if config.preload_enabled():
        preload_task = asyncio.create_task(elevenlabs.preload())
    try:
        yield
    finally:
        if preload_task is not None:
            preload_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await preload_task
        await elevenlabs.close_client()


app = FastAPI(title="DRONE 254", version="1.0.0", lifespan=lifespan)
install_origin_guard(app)
app.include_router(mission_api)


def _file_response(path: Path) -> Response:
    return FileResponse(path)


@app.get("/api/status")
async def status() -> dict[str, bool]:
    return {"eleven": config.HAS_KEY, "nvidia": bool(config.NVIDIA_API_KEY)}


@app.get("/api/info")
async def info() -> dict[str, Any]:
    return mpesa.info()


@app.get("/api/tts")
async def tts(text: str = Query(default="")) -> Response:
    if not config.HAS_KEY:
        return Response("no key", status_code=503)
    cleaned = text.strip()
    if not cleaned or len(cleaned) > 400:
        return Response("bad text", status_code=400)
    try:
        data = await elevenlabs.tts(cleaned)
    except Exception as exc:  # noqa: BLE001 - surfaced as a plain-text 502
        log.exception("TTS failed")
        return Response(str(exc), status_code=502)
    return Response(content=data, headers=AUDIO_HEADERS)


@app.get("/api/sfx")
async def sfx(name: str = Query(default="")) -> Response:
    if not config.HAS_KEY:
        return Response("no key", status_code=503)
    if name not in elevenlabs.SFX:
        return Response("unknown sfx", status_code=404)
    try:
        data = await elevenlabs.sfx(name)
    except Exception as exc:  # noqa: BLE001
        log.exception("SFX failed")
        return Response(str(exc), status_code=502)
    return Response(content=data, headers=AUDIO_HEADERS)


@app.get("/api/check")
async def check(id: str = Query(default="")) -> dict[str, Any]:
    return await mpesa.check(id)


@app.post("/api/stk")
async def stk(request: Request) -> Response:
    status_code, payload = await mpesa.stk_endpoint(await request.body())
    if status_code == 200:
        return JSONResponse(payload)
    return JSONResponse(payload, status_code=status_code)


@app.get("/pay")
async def pay_page() -> Response:
    path = config.FRONTEND_DIST / "pay.html"
    if not path.is_file():
        return Response("not found", status_code=404)
    return _file_response(path)


@app.get("/")
async def index() -> Response:
    path = resolve_static(config.FRONTEND_DIST, "/index.html")
    if path is None or not path.is_file():
        return Response("not found", status_code=404)
    return _file_response(path)


@app.get("/{full_path:path}")
async def static_files(full_path: str) -> Response:
    path = resolve_static(config.FRONTEND_DIST, "/" + full_path)
    if path is None or not path.is_file():
        return Response("not found", status_code=404)
    return _file_response(path)


@app.exception_handler(httpx.RequestError)
async def _upstream_error(_request: Request, exc: httpx.RequestError) -> Response:
    return Response(str(exc), status_code=502)