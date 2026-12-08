"""Standalone M-Pesa server: port 2541.

Serves the standalone M-Pesa page at / and the same M-Pesa API as the game server.
Any other path is a 404; unhandled errors return a JSON 500.
"""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from . import config, mpesa

log = logging.getLogger("drone254.mpesa_server")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    yield


app = FastAPI(title="DRONE 254 M-Pesa", version="1.0.0", lifespan=lifespan)


@app.get("/")
async def index() -> Response:
    path = config.FRONTEND_DIST / "pay.html"
    if not path.is_file():
        return Response("not found", status_code=404)
    return FileResponse(path)


@app.get("/assets/{full_path:path}")
async def assets(full_path: str) -> Response:
    """Serve the hashed assets of the standalone page (the 2540 server does this via its SPA handler)."""
    root = (config.FRONTEND_DIST / "assets").resolve()
    path = (root / full_path).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        return Response("not found", status_code=404)
    return FileResponse(path)


@app.get("/api/info")
async def info() -> dict:
    return mpesa.info()


@app.post("/api/stk")
async def stk(request: Request) -> Response:
    status_code, payload = await mpesa.stk_endpoint(await request.body())
    return JSONResponse(payload, status_code=status_code)


@app.get("/api/check")
async def check(id: str = Query(default="")) -> dict:
    return await mpesa.check(id)


@app.get("/{full_path:path}")
async def not_found(full_path: str) -> Response:
    log.warning("No such route: %s", full_path)
    return Response("not found", status_code=404)


@app.exception_handler(Exception)
async def unhandled(_request: Request, exc: Exception) -> JSONResponse:
    log.exception("Unhandled M-Pesa error")
    return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)