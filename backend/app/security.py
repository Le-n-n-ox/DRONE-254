"""Origin checks and the static-file guard (migration spec 3.5 / 3.6)."""
from __future__ import annotations

import posixpath
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import unquote

from fastapi import FastAPI, Request, Response

ALLOWED_API_ORIGINS = {
    "http://127.0.0.1:2540",
    "http://localhost:2540",
    # Vite dev server origins (documented in MIGRATION_REPORT.md; not part of the
    # original server, but needed for the Vite proxy/dev workflow).
    "http://127.0.0.1:5173",
    "http://localhost:5173",
}


def allowed_origins() -> set[str]:
    """Origins allowed to call the API: the fixed loopback set plus the optional
    ``DRONE254_EXTRA_ORIGINS`` setting (empty by default).  Re-read on every
    call so tests and operators can change it without a restart."""
    from . import config as _config

    return set(ALLOWED_API_ORIGINS) | _config.extra_origins()

# Substrings that must never appear in a publicly served path.
_FORBIDDEN_PARTS = ("config", "audio-cache", "backend", ".venv")


def is_forbidden_path(raw_path: str) -> bool:
    """True when the URL path must not be served from the frontend build."""
    decoded = unquote(raw_path)
    if "\x00" in decoded:
        return True

    segments = [seg for seg in re.split(r"[/\\]", decoded) if seg not in ("", ".")]
    if any(seg == ".." or seg.startswith(".") for seg in segments):
        return True

    lowered = decoded.lower()
    if ".env" in lowered:
        return True
    return any(part in lowered for part in _FORBIDDEN_PARTS)


def resolve_static(dist: Path, url_path: str) -> Path | None:
    """Resolve a URL path inside *dist*, or return None when it is not allowed."""
    if is_forbidden_path(url_path):
        return None

    path = unquote(url_path.split("?", 1)[0])
    normalized = posixpath.normpath(path)
    if normalized in ("/", "."):
        normalized = "/index.html"

    root = dist.resolve()
    candidate = (root / normalized.lstrip("/")).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate


def install_origin_guard(app: FastAPI) -> None:
    """Mirror server.js: allow file:// (Origin: null) and the dev origins."""

    @app.middleware("http")
    async def _guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        origin = request.headers.get("origin")
        if origin == "null":
            response = await call_next(request)
            response.headers["Access-Control-Allow-Origin"] = "null"
            return response
        if (
            origin
            and request.url.path.startswith("/api/")
            and origin not in allowed_origins()
        ):
            return Response("forbidden", status_code=403)
        return await call_next(request)