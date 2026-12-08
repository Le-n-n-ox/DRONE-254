from __future__ import annotations

import asyncio
import base64
import json
import re
from datetime import datetime

import httpx
import pytest
import respx

from app import mpesa

BASE = "https://sandbox.safaricom.co.ke"
CONFIG = {
    "environment": "sandbox",
    "consumer_key": "test_key",
    "consumer_secret": "test_secret",
    "passkey": "123456",
    "shortcode": "601234",
    "amount": "100",
    "account_reference": "Ref-123456789012345",
    "callback_url": "",
    "transaction_type": "",
}


@pytest.fixture(autouse=True)
def _reset_token_cache():
    mpesa.reset_token_cache()
    yield
    mpesa.reset_token_cache()


def _oauth_route():
    return respx.get(f"{BASE}/oauth/v1/generate?grant_type=client_credentials").mock(
        return_value=httpx.Response(200, json={"access_token": "token-123", "expires_in": 3600})
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("0712345678", "254712345678"),
        ("712345678", "254712345678"),
        ("+254 112 345 678", "254112345678"),
        ("0812345678", None),
        ("", None),
        ("254712345678", "254712345678"),
        (" 0712 345 678 ", "254712345678"),
        ("abc", None),
    ],
)
def test_to254(raw: str, expected: str | None) -> None:
    assert mpesa.to254(raw) == expected


def test_to254_non_string_is_stringified() -> None:
    assert mpesa.to254(712345678) == "254712345678"


def test_password_format_and_base64() -> None:
    result = mpesa.password(CONFIG)
    timestamp = result["Timestamp"]
    assert re.fullmatch(r"\d{14}", timestamp)
    expected = base64.b64encode(
        f"{CONFIG['shortcode']}{CONFIG['passkey']}{timestamp}".encode("utf-8")
    ).decode("ascii")
    assert result["Password"] == expected

    parsed = datetime.strptime(timestamp, "%Y%m%d%H%M%S")
    assert abs((datetime.now() - parsed).total_seconds()) < 5


def test_check_state_paid() -> None:
    assert _run_check({"ResultCode": 0, "ResultDesc": "Success"}) == {
        "state": "paid",
        "desc": "Success",
    }


def test_check_state_failed() -> None:
    assert _run_check({"ResultCode": 1, "ResultDesc": "Cancelled"}) == {
        "state": "failed",
        "desc": "Cancelled",
    }


def test_check_state_failed_without_desc() -> None:
    assert _run_check({"ResultCode": 2}) == {"state": "failed", "desc": ""}


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"errorCode": 4999},
        {"ResultCode": "4999"},
        {"ResultCode": "500.001.1001"},
        {"ResultCode": 0, "ResultDesc": "processing request"},
        {"ResultCode": 0, "ResultDesc": "Request is processing"},
    ],
)
def test_check_state_waiting(payload: dict) -> None:
    assert _run_check(payload) == {"state": "waiting"}


def _run_check(payload: dict) -> dict:
    with respx.mock:
        _oauth_route()
        respx.post(f"{BASE}/mpesa/stkpushquery/v1/query").mock(
            return_value=httpx.Response(200, json=payload)
        )
        return asyncio.run(mpesa.check("CK_123", cfg=CONFIG))


async def test_stk_push_body_and_success() -> None:
    with respx.mock:
        _oauth_route()
        route = respx.post(f"{BASE}/mpesa/stkpush/v1/processrequest").mock(
            return_value=httpx.Response(
                200, json={"ResponseCode": "0", "CheckoutRequestID": "CK_1"}
            )
        )
        result = await mpesa.stk_push("254712345678", cfg=CONFIG)

    assert result == {"ok": True, "id": "CK_1"}
    assert route.call_count == 1
    body = json.loads(route.calls[0].request.content)
    assert body["BusinessShortCode"] == "601234"
    assert body["PartyA"] == "254712345678"
    assert body["PartyB"] == "601234"
    assert body["PhoneNumber"] == "254712345678"
    assert body["Amount"] == 100
    assert body["TransactionType"] == "CustomerPayBillOnline"
    assert body["CallBackURL"] == "https://example.com/mpesa/callback"
    assert body["AccountReference"] == "Ref-12345678"
    assert body["TransactionDesc"] == "Ref-123456789"
    assert len(body["AccountReference"]) == 12
    assert len(body["TransactionDesc"]) == 13

    decoded = base64.b64decode(body["Password"]).decode("utf-8")
    assert decoded.startswith("601234123456")
    assert decoded.endswith(body["Timestamp"])
    assert re.fullmatch(r"\d{14}", body["Timestamp"])


async def test_stk_push_defaults() -> None:
    config_no_amount = {**CONFIG, "amount": "", "account_reference": "", "callback_url": ""}
    with respx.mock:
        _oauth_route()
        route = respx.post(f"{BASE}/mpesa/stkpush/v1/processrequest").mock(
            return_value=httpx.Response(200, json={"ResponseCode": "0", "CheckoutRequestID": "CK_2"})
        )
        result = await mpesa.stk_push("0712345678", cfg=config_no_amount)

    assert result["ok"] is True
    body = json.loads(route.calls[0].request.content)
    assert body["Amount"] == 1
    assert body["TransactionType"] == "CustomerPayBillOnline"
    assert body["AccountReference"] == "Payment"
    assert body["TransactionDesc"] == "Payment"
    assert body["CallBackURL"] == "https://example.com/mpesa/callback"


async def test_stk_push_reports_daraja_error() -> None:
    with respx.mock:
        _oauth_route()
        respx.post(f"{BASE}/mpesa/stkpush/v1/processrequest").mock(
            return_value=httpx.Response(
                200, json={"ResponseCode": "1", "errorMessage": "Invalid amount"}
            )
        )
        result = await mpesa.stk_push("0712345678", cfg=CONFIG)

    assert result == {"ok": False, "error": "Invalid amount"}


async def test_stk_push_non_json_response() -> None:
    with respx.mock:
        _oauth_route()
        respx.post(f"{BASE}/mpesa/stkpush/v1/processrequest").mock(
            return_value=httpx.Response(500, text="boom")
        )
        result = await mpesa.stk_push("0712345678", cfg=CONFIG)

    assert result["ok"] is False
    assert result["error"] == "HTTP 500: boom"


async def test_token_cache_avoids_second_oauth_request() -> None:
    with respx.mock:
        oauth = _oauth_route()
        respx.post(f"{BASE}/mpesa/stkpush/v1/processrequest").mock(
            return_value=httpx.Response(200, json={"ResponseCode": "0", "CheckoutRequestID": "CK"})
        )
        await mpesa.stk_push("0712345678", cfg=CONFIG)
        await mpesa.stk_push("0712345678", cfg=CONFIG)

    assert oauth.call_count == 1


async def test_login_failure_message() -> None:
    with respx.mock:
        respx.get(f"{BASE}/oauth/v1/generate?grant_type=client_credentials").mock(
            return_value=httpx.Response(401, json={"error": "invalid_client"})
        )
        with pytest.raises(mpesa.DarajaError) as exc:
            await mpesa.stk_push("0712345678", cfg=CONFIG)

    assert str(exc.value) == (
        "Daraja login failed (HTTP 401) - check consumer key/secret"
    )


async def test_check_state_uses_result_code_zero_as_string() -> None:
    with respx.mock:
        _oauth_route()
        respx.post(f"{BASE}/mpesa/stkpushquery/v1/query").mock(
            return_value=httpx.Response(200, json={"ResultCode": 0, "ResultDesc": "OK"})
        )
        result = await mpesa.check("CK_9", cfg=CONFIG)

    assert result == {"state": "paid", "desc": "OK"}


def test_stk_endpoint_invalid_phone_does_not_call_daraja() -> None:
    import asyncio

    with respx.mock:
        route = respx.post(f"{BASE}/mpesa/stkpush/v1/processrequest").mock(
            return_value=httpx.Response(200, json={})
        )
        status, body = asyncio.run(mpesa.stk_endpoint(b'{"phone": "123"}'))

    assert status == 400
    assert body == {
        "ok": False,
        "error": "That doesn't look like a Safaricom number (e.g. 0712345678)",
    }
    assert route.call_count == 0


async def test_stk_endpoint_success_normalises_phone() -> None:
    with respx.mock:
        _oauth_route()
        route = respx.post(f"{BASE}/mpesa/stkpush/v1/processrequest").mock(
            return_value=httpx.Response(200, json={"ResponseCode": "0", "CheckoutRequestID": "CK_X"})
        )
        status, body = await mpesa.stk_endpoint(b'{"phone": "+254 712 345 678"}')

    assert status == 200
    assert body == {"ok": True, "id": "CK_X", "phone": "254712345678"}
    assert json.loads(route.calls[0].request.content)["PartyA"] == "254712345678"


def test_info_reads_config_on_every_call(tmp_path, monkeypatch) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"amount": 50, "environment": "sandbox"}), encoding="utf-8")
    monkeypatch.setattr(mpesa.config, "MPEZA_CONFIG_PATH", path)

    assert mpesa.info() == {"amount": 50, "env": "sandbox"}

    path.write_text(json.dumps({"amount": 75, "environment": "production"}), encoding="utf-8")
    assert mpesa.info() == {"amount": 75, "env": "production"}


def test_info_defaults_to_one(tmp_path, monkeypatch) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"amount": 0, "environment": "sandbox"}), encoding="utf-8")
    monkeypatch.setattr(mpesa.config, "MPEZA_CONFIG_PATH", path)

    assert mpesa.info() == {"amount": 1, "env": "sandbox"}


def test_info_defaults_to_one_when_missing(tmp_path, monkeypatch) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"environment": "sandbox"}), encoding="utf-8")
    monkeypatch.setattr(mpesa.config, "MPEZA_CONFIG_PATH", path)

    assert mpesa.info()["amount"] == 1