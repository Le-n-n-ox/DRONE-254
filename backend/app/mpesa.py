"""M-Pesa Daraja (Safaricom) logic - a port of mpesa-prompt/mpesa.js.

Settings are re-read from mpesa-prompt/config.json on every request, exactly like
the original. Nothing here writes the credentials anywhere.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import time
from datetime import datetime
from typing import Any

import httpx

from . import config

log = logging.getLogger("drone254.mpesa")

TIMEOUT = 30.0
DEFAULT_CALLBACK = "https://example.com/mpesa/callback"
DEFAULT_TRANSACTION_TYPE = "CustomerPayBillOnline"


class DarajaError(Exception):
    """Daraja (or the local config) could not complete a request."""


def load_config() -> dict[str, Any]:
    return json.loads(config.MPEZA_CONFIG_PATH.read_text(encoding="utf-8"))


def _host(cfg: dict[str, Any]) -> str:
    return (
        "https://api.safaricom.co.ke"
        if cfg.get("environment") == "production"
        else "https://sandbox.safaricom.co.ke"
    )


def _basic_auth(cfg: dict[str, Any]) -> str:
    raw = f"{cfg['consumer_key']}:{cfg['consumer_secret']}"
    return base64.b64encode(raw.encode("utf-8")).decode("ascii")


_token_value: str | None = None
_token_expires_at: float = 0.0


def reset_token_cache() -> None:
    global _token_value, _token_expires_at
    _token_value = None
    _token_expires_at = 0.0


async def get_token(cfg: dict[str, Any], client: httpx.AsyncClient) -> str:
    global _token_value, _token_expires_at
    now = time.time()
    if _token_value and now < _token_expires_at:
        return _token_value

    response = await client.get(
        f"{_host(cfg)}/oauth/v1/generate?grant_type=client_credentials",
        headers={"Authorization": f"Basic {_basic_auth(cfg)}"},
    )
    try:
        data = response.json()
    except ValueError:
        data = {}
    if not isinstance(data, dict) or not data.get("access_token"):
        raise DarajaError(
            f"Daraja login failed (HTTP {response.status_code}) - check consumer key/secret"
        )

    _token_value = str(data["access_token"])
    expires_in = int(data.get("expires_in") or 3599)
    _token_expires_at = time.time() + (expires_in - 60)
    return _token_value


def password(cfg: dict[str, Any]) -> dict[str, str]:
    now = datetime.now()
    stamp = (
        f"{now.year:04d}{now.month:02d}{now.day:02d}"
        f"{now.hour:02d}{now.minute:02d}{now.second:02d}"
    )
    return {
        "Password": base64.b64encode(
            f"{cfg['shortcode']}{cfg['passkey']}{stamp}".encode("utf-8")
        ).decode("ascii"),
        "Timestamp": stamp,
    }


async def _post(
    cfg: dict[str, Any], client: httpx.AsyncClient, path: str, body: dict[str, Any]
) -> dict[str, Any]:
    token = await get_token(cfg, client)
    response = await client.post(
        f"{_host(cfg)}{path}",
        json=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    text = response.text
    try:
        data = json.loads(text)
    except ValueError:
        return {"errorMessage": f"HTTP {response.status_code}: {text[:200]}"}
    if not isinstance(data, dict):
        return {"errorMessage": f"HTTP {response.status_code}: {text[:200]}"}
    return data


def to254(phone: object) -> str | None:
    digits = "".join(ch for ch in str(phone) if ch.isdigit())
    if digits.startswith("0"):
        digits = "254" + digits[1:]
    elif len(digits) == 9:
        digits = "254" + digits
    return digits if _valid(digits) else None


def _valid(phone: str) -> bool:
    return re.fullmatch(r"254[17]\d{8}", phone) is not None


async def stk_push(phone: str, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    config_data = cfg or load_config()
    cred = password(config_data)
    amount_raw = config_data.get("amount")
    try:
        amount = int(float(amount_raw)) if amount_raw not in (None, "") else 0
    except (TypeError, ValueError):
        amount = 0
    if amount <= 0:
        amount = 1

    reference = str(config_data.get("account_reference") or "Payment")
    body = {
        "BusinessShortCode": config_data["shortcode"],
        **cred,
        "TransactionType": config_data.get("transaction_type") or DEFAULT_TRANSACTION_TYPE,
        "Amount": amount,
        "PartyA": phone,
        "PartyB": config_data["shortcode"],
        "PhoneNumber": phone,
        "CallBackURL": config_data.get("callback_url") or DEFAULT_CALLBACK,
        "AccountReference": reference[:12],
        "TransactionDesc": reference[:13],
    }
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        result = await _post(config_data, client, "/mpesa/stkpush/v1/processrequest", body)

    if str(result.get("ResponseCode")) == "0":
        return {"ok": True, "id": result.get("CheckoutRequestID")}
    return {
        "ok": False,
        "error": result.get("errorMessage")
        or result.get("ResponseDescription")
        or json.dumps(result),
    }


async def check(checkout_id: str, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    config_data = cfg or load_config()
    body = {
        "BusinessShortCode": config_data["shortcode"],
        **password(config_data),
        "CheckoutRequestID": checkout_id,
    }
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        result = await _post(config_data, client, "/mpesa/stkpushquery/v1/query", body)

    code = str(result["ResultCode"]) if "ResultCode" in result else str(
        result.get("errorCode") or ""
    )
    raw = json.dumps(result, ensure_ascii=False)
    if (
        "ResultCode" not in result
        or code == "4999"
        or code == "500.001.1001"
        or "processing" in raw.lower()
    ):
        return {"state": "waiting"}
    return {
        "state": "paid" if code == "0" else "failed",
        "desc": result.get("ResultDesc") or "",
    }


async def stk_endpoint(raw_body: bytes) -> tuple[int, dict[str, Any]]:
    """Handle POST /api/stk, returning (http status, JSON body)."""
    try:
        payload = json.loads(raw_body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        payload = {}
    phone = to254(payload.get("phone")) if isinstance(payload, dict) else None
    if not phone:
        return (
            400,
            {
                "ok": False,
                "error": "That doesn't look like a Safaricom number (e.g. 0712345678)",
            },
        )

    try:
        result = await stk_push(phone)
    except Exception as exc:  # noqa: BLE001 - surfaced to the caller as a 502
        log.warning("%s M-Pesa %s FAILED: %s", _now(), phone, exc)
        return 502, {"ok": False, "error": str(exc), "phone": phone}

    log.info("%s M-Pesa %s %s", _now(), phone, "prompt sent" if result["ok"] else f"FAILED: {result.get('error')}")
    return (200 if result["ok"] else 502), {**result, "phone": phone}


def _now() -> str:
    return datetime.now().strftime("%H:%M:%S")


def info() -> dict[str, Any]:
    config_data = load_config()
    try:
        amount = int(float(config_data.get("amount") or 0))
    except (TypeError, ValueError):
        amount = 0
    if amount <= 0:
        amount = 1
    return {"amount": amount, "env": config_data.get("environment", "")}