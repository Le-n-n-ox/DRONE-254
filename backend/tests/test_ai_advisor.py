"""Tests for the NVIDIA assistant. Every external call is mocked with respx."""
from __future__ import annotations

import httpx
import pytest
import respx

from app.autonomy import ai_advisor
from app.autonomy.ai_advisor import (
    AIAdvisor,
    AIError,
    AIResponseInvalid,
    AIUnavailable,
    validate_summary,
)
from app.autonomy.models import FlightLogTotals, MissionSummary

KEY = "test-nvidia-key-do-not-leak"
BASE = "https://integrate.api.nvidia.com/v1"
MODEL = "nvidia/test-model"


def totals() -> FlightLogTotals:
    return FlightLogTotals(
        area_ha=2.5,
        litres_l=25.0,
        duration_min=12.5,
        plants_treated=120,
        refills=1,
        distance_m=800.0,
        min_battery_pct=42.0,
        final_state="DONE",
    )


def payload(content: object) -> dict:
    return {"choices": [{"message": {"content": content}}]}


def advisor(**kwargs) -> AIAdvisor:
    kwargs.setdefault("sleep", _instant)
    return AIAdvisor(**kwargs)


async def _instant(_seconds: float) -> None:
    return None


@respx.mock
async def test_plan_success_clamps_rate():
    route = respx.post(f"{BASE}/chat/completions").mock(
        return_value=httpx.Response(200, json=payload(
            '{"action":"spray_full","field_id":"demo","rate_l_per_ha":999,'
            '"skip_zones":["pond"],"notes":"go"}'
        ))
    )
    adv = advisor()
    draft = await adv.plan_from_text(
        "spray the whole demo field",
        field_id="demo",
        allowed_fields=["demo", "other"],
        allowed_zones=["pond", "house"],
        rate_bounds=(2.0, 40.0),
    )
    assert draft["action"] == "spray_full"
    assert draft["field_id"] == "demo"
    assert draft["rate_l_per_ha"] == 40.0  # clamped
    assert draft["skip_zones"] == ["pond"]
    assert route.call_count == 1


@respx.mock
async def test_plan_content_none_is_failure():
    respx.post(f"{BASE}/chat/completions").mock(
        return_value=httpx.Response(200, json=payload(None))
    )
    adv = advisor()
    with pytest.raises(AIError):
        await adv.plan_from_text("spray it", field_id="demo",
                                allowed_fields=["demo"], allowed_zones=[])


@respx.mock
async def test_plan_invalid_json():
    respx.post(f"{BASE}/chat/completions").mock(
        return_value=httpx.Response(200, json=payload("not json at all"))
    )
    adv = advisor()
    with pytest.raises(AIResponseInvalid):
        await adv.plan_from_text("spray it", field_id="demo",
                                allowed_fields=["demo"], allowed_zones=[])


@respx.mock
async def test_plan_unknown_field_and_zone_rejected():
    respx.post(f"{BASE}/chat/completions").mock(
        return_value=httpx.Response(200, json=payload(
            '{"action":"spray_full","field_id":"ghost","rate_l_per_ha":10,'
            '"skip_zones":["magic"]}'
        ))
    )
    adv = advisor()
    with pytest.raises(AIResponseInvalid):
        await adv.plan_from_text("spray ghost", field_id="demo",
                                allowed_fields=["demo"], allowed_zones=["pond"])


@respx.mock
async def test_plan_unknown_json_key_rejected():
    respx.post(f"{BASE}/chat/completions").mock(
        return_value=httpx.Response(200, json=payload(
            '{"action":"survey","field_id":"demo","rate_l_per_ha":10,"extra":1}'
        ))
    )
    adv = advisor()
    with pytest.raises(AIResponseInvalid):
        await adv.plan_from_text("survey", field_id="demo",
                                allowed_fields=["demo"], allowed_zones=[])


@respx.mock
async def test_summary_numbers_must_match_log():
    respx.post(f"{BASE}/chat/completions").mock(
        return_value=httpx.Response(200, json=payload(
            '{"headline":"h","en":"e","sw":"s",'
            '"stats":{"area_ha":9.9,"litres":1,"duration_min":1,'
            '"plants_treated":1,"refills":1},"warnings":[]}'
        ))
    )
    adv = advisor()
    summary = await adv.summary_from_totals(totals())
    assert summary.ai_generated is False
    assert summary.stats.area_ha == totals().area_ha  # template fallback
    assert any("flight log" in w for w in summary.warnings)


def test_validate_summary_rejects_invented_numbers():
    good = MissionSummary(
        headline="h", en="e", sw="s", stats=totals(), warnings=[], ai_generated=True
    )
    assert validate_summary(good, totals()) == []
    bad = good.model_copy(update={"stats": good.stats.model_copy(update={"area_ha": 99.0})})
    problems = validate_summary(bad, totals())
    assert any("area_ha" in p for p in problems)


@respx.mock
async def test_429_then_success_retries_once():
    route = respx.post(f"{BASE}/chat/completions").mock(
        side_effect=[
            httpx.Response(429),
            httpx.Response(200, json=payload(
                '{"action":"survey","field_id":"demo","rate_l_per_ha":10}'
            )),
        ]
    )
    adv = advisor()
    draft = await adv.plan_from_text("survey", field_id="demo",
                                    allowed_fields=["demo"], allowed_zones=[])
    assert draft["action"] == "survey"
    assert route.call_count == 2


@respx.mock
async def test_500_twice_raises():
    respx.post(f"{BASE}/chat/completions").mock(
        side_effect=[httpx.Response(500), httpx.Response(500)]
    )
    adv = advisor()
    with pytest.raises(AIError):
        await adv.plan_from_text("spray", field_id="demo",
                                allowed_fields=["demo"], allowed_zones=[])


@respx.mock
async def test_timeout_raises():
    respx.post(f"{BASE}/chat/completions").mock(
        side_effect=httpx.ReadTimeout("too slow")
    )
    adv = advisor()
    with pytest.raises(AIError):
        await adv.plan_from_text("spray", field_id="demo",
                                allowed_fields=["demo"], allowed_zones=[])


@respx.mock
async def test_missing_key_makes_no_call(monkeypatch):
    monkeypatch.setattr(
        ai_advisor.config, "nvidia_settings", lambda: ("", BASE, MODEL, 30)
    )
    route = respx.post(f"{BASE}/chat/completions")
    adv = advisor()
    with pytest.raises(AIUnavailable):
        await adv.plan_from_text("spray", field_id="demo",
                                allowed_fields=["demo"], allowed_zones=[])
    assert route.call_count == 0


@respx.mock
async def test_call_cap_enforced(monkeypatch):
    monkeypatch.setattr(
        ai_advisor.config, "nvidia_settings", lambda: (KEY, BASE, MODEL, 1)
    )
    respx.post(f"{BASE}/chat/completions").mock(
        return_value=httpx.Response(200, json=payload(
            '{"action":"survey","field_id":"demo","rate_l_per_ha":10}'
        ))
    )
    adv = advisor(max_calls_per_hour=1)
    await adv.plan_from_text("one", field_id="demo",
                            allowed_fields=["demo"], allowed_zones=[])
    with pytest.raises(AIUnavailable):
        await adv.plan_from_text("two", field_id="demo",
                                allowed_fields=["demo"], allowed_zones=[])


@respx.mock
async def test_key_never_in_response_or_error():
    secret = "sk-supER-secret-value-123"
    def _settings_with_secret():
        return (secret, BASE, MODEL, 30)

    original = ai_advisor.config.nvidia_settings
    ai_advisor.config.nvidia_settings = _settings_with_secret  # type: ignore[assignment]
    try:
        respx.post(f"{BASE}/chat/completions").mock(
            return_value=httpx.Response(200, json=payload(
                '{"action":"survey","field_id":"demo","rate_l_per_ha":10}'
            ))
        )
        adv = advisor()
        draft = await adv.plan_from_text("spray", field_id="demo",
                                        allowed_fields=["demo"], allowed_zones=[])
        assert secret not in str(draft)
        assert secret not in str(adv.last_status)
    finally:
        ai_advisor.config.nvidia_settings = original  # type: ignore[assignment]

# ---------------------------------------------------------------------------
# Round-2 step 6: live smoke over real localhost HTTP (no mocks)
# ---------------------------------------------------------------------------
class _StubNVIDIA:
    """A stub NVIDIA chat endpoint on a real localhost socket."""

    def __init__(self, content: str) -> None:
        import json as _json
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        body = _json.dumps(payload(content)).encode()
        seen: dict[str, str] = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 - stdlib name
                length = int(self.headers.get("Content-Length", 0))
                self.rfile.read(length)
                seen["path"] = self.path
                seen["auth"] = self.headers.get("Authorization", "")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.seen = seen
        import threading

        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def __enter__(self) -> "_StubNVIDIA":
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._server.shutdown()
        self._thread.join(timeout=10)


async def test_live_localhost_smoke_round_trip(monkeypatch):
    """Real sockets, real JSON: the advisor talks to a stub NVIDIA endpoint
    over localhost HTTP with no respx mocks anywhere in the path."""
    monkeypatch.setattr(ai_advisor.config, "nvidia_settings", lambda: (KEY, BASE, MODEL, 30))
    with _StubNVIDIA(
        '{"action":"spray_full","field_id":"demo","rate_l_per_ha":10}'
    ) as stub:
        monkeypatch.setattr(
            ai_advisor.config, "nvidia_settings", lambda: (KEY, stub.base_url, MODEL, 30)
        )
        adv = advisor()
        draft = await adv.plan_from_text(
            "spray the whole demo field",
            field_id="demo",
            allowed_fields=["demo"],
            allowed_zones=[],
        )
    assert draft["action"] == "spray_full"
    assert draft["field_id"] == "demo"
    assert stub.seen["path"] == "/v1/chat/completions"
    assert stub.seen["auth"] == f"Bearer {KEY}"
