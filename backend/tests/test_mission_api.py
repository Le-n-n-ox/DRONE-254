"""Mission API + WebSocket (HERMES_FIX_PROMPT.md step 2).

One wall-clock mission lifecycle (start, controls, status, log, export, live
telemetry) plus fast checks that need no running mission.
"""
from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import api as api_module
from app.autonomy import field_model
from app.autonomy.mission import MissionState
from app.main import app


def _wait_until(predicate, timeout_s: float) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture()
def client() -> TestClient:
    with TestClient(app) as test_client:
        yield test_client
        # Never leak a running mission into the next test.
        try:
            test_client.post("/api/mission/stop")
        except Exception:
            pass
    _wait_until(lambda: api_module._RUNNER.mission is None, timeout_s=30.0)
    api_module._RUNNER.reset()


def _field_id(client: TestClient) -> str:
    return field_model.list_fields()[0].id


def _plan(client: TestClient, **kwargs: Any) -> dict[str, Any]:
    payload = {"field_id": _field_id(client), "mode": "survey"}
    payload.update(kwargs)
    response = client.post("/api/mission/plan", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------------------
# Fields and planning (no mission needed)
# ---------------------------------------------------------------------------
def test_fields_list_get_and_create(client: TestClient) -> None:
    fields = client.get("/api/fields").json()
    assert len(fields) >= 1
    first = client.get(f"/api/fields/{fields[0]['id']}").json()
    assert first["id"] == fields[0]["id"]
    assert client.get("/api/fields/no-such-field").status_code == 404
    created = client.post(
        "/api/fields",
        json={
            "id": "api-test-field",
            "name": "API test",
            "boundary": [[0, 0], [20, 0], [20, 20], [0, 20]],
            "home": [2, 2],
            "refill": [18, 2],
        },
    )
    assert created.status_code == 201, created.text
    bad = client.post(
        "/api/fields",
        json={
            "id": "api-bad-field",
            "boundary": [[0, 0], [1, 1]],
            "home": [0, 0],
        },
    )
    assert bad.status_code == 422


def test_plan_preview_modes(client: TestClient) -> None:
    for mode in ("full_coverage", "survey"):
        preview = _plan(client, mode=mode)
        assert preview["plan"]["mode"] == mode
        assert preview["approval_id"]
        assert "Approve" in preview["note"]
    spot = _plan(
        client,
        mode="spot_spray",
        targets=[[-10, -10], [0, -10], [10, -10]],
    )
    assert spot["plan"]["mode"] == "spot_spray"
    assert client.post("/api/mission/plan", json={"field_id": "nope"}).status_code == 404
    too_few = client.post(
        "/api/mission/plan",
        json={"field_id": _field_id(client), "mode": "spot_spray", "targets": [[5, 5]]},
    )
    assert too_few.status_code == 422
    in_zone = client.post(
        "/api/mission/plan",
        json={
            "field_id": _field_id(client),
            "mode": "spot_spray",
            "targets": [[5, 5], [0, -10], [10, -10]],
        },
    )
    assert in_zone.status_code == 422  # (5, 5) is inside a no-spray zone
    bad_zone = client.post(
        "/api/mission/plan",
        json={"field_id": _field_id(client), "skip_zones": ["no-such-zone"]},
    )
    assert bad_zone.status_code == 422


def test_start_approval_rules(client: TestClient) -> None:
    preview = _plan(client)
    plan_id = preview["plan"]["id"]
    assert (
        client.post(
            "/api/mission/start", json={"plan_id": "nope", "approval_id": "x"}
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/mission/start", json={"plan_id": plan_id, "approval_id": "nope"}
        ).status_code
        == 403
    )
    # A different plan (identical payloads plan deterministically to the
    # same id, so change the mode to force a mismatch).
    other = _plan(client, mode="full_coverage")
    assert other["plan"]["id"] != plan_id
    mismatched = client.post(
        "/api/mission/start",
        json={"plan_id": plan_id, "approval_id": other["approval_id"]},
    )
    assert mismatched.status_code == 403
    api_module._APPROVALS[preview["approval_id"]]["expires"] = time.time() - 1.0
    expired = client.post(
        "/api/mission/start", json={"plan_id": plan_id, "approval_id": preview["approval_id"]}
    )
    assert expired.status_code == 403


def test_controls_without_mission_are_404(client: TestClient) -> None:
    for path in ("/api/mission/pause", "/api/mission/resume", "/api/mission/stop",
                 "/api/mission/return-home", "/api/mission/abort"):
        assert client.post(path).status_code == 404, path
    assert client.get("/api/mission/status").json()["status"] == "idle"
    assert client.get("/api/mission/nope/log").status_code == 404
    assert client.get("/api/mission/nope/export").status_code == 404


def test_ws_reports_idle_without_mission(client: TestClient) -> None:
    with client.websocket_connect("/ws/telemetry") as ws:
        message = ws.receive_json()
        assert message["type"] == "idle"
        assert message["state"] == MissionState.IDLE.value


# ---------------------------------------------------------------------------
# Full lifecycle on one fast mission
# ---------------------------------------------------------------------------
def test_mission_lifecycle_controls_status_log_export_and_ws(client: TestClient) -> None:
    preview = _plan(client)
    started = client.post(
        "/api/mission/start",
        json={"plan_id": preview["plan"]["id"], "approval_id": preview["approval_id"]},
    )
    assert started.status_code == 200, started.text
    mission_id = started.json()["mission_id"]
    api_module._RUNNER._speed = 100.0  # wall-clock test: fly the sim fast

    status = client.get("/api/mission/status").json()
    assert status["mission_id"] == mission_id

    assert _wait_until(
        lambda: client.get("/api/mission/status").json().get("state")
        in (MissionState.TRANSIT.value, MissionState.SPRAYING.value),
        timeout_s=30.0,
    ), "mission never got airborne"

    # Live telemetry while it flies.
    with client.websocket_connect("/ws/telemetry") as ws:
        message = ws.receive_json()
        assert message["type"] == "telemetry"
        assert message["mission_id"] == mission_id
        assert message["telemetry"]["x"] is not None

    # Pause and resume.
    assert client.post("/api/mission/pause").status_code == 200
    assert client.get("/api/mission/status").json()["state"] == MissionState.PAUSED.value
    assert client.post("/api/mission/resume").status_code == 200
    assert client.get("/api/mission/status").json()["state"] in (
        MissionState.TRANSIT.value,
        MissionState.SPRAYING.value,
    )

    # Return-home works from the API (it used to 404 on a wrong action name).
    assert client.post("/api/mission/return-home").status_code == 200

    def _homing_or_done() -> bool:
        body = client.get("/api/mission/status").json()
        return body.get("state") in (
            MissionState.RETURN_HOME.value,
            MissionState.LANDING.value,
            MissionState.DONE.value,
            MissionState.FAILED.value,
        ) or body.get("status") == "idle"  # landed and cleared already

    assert _wait_until(_homing_or_done, timeout_s=30.0), "return-home never engaged"

    # Log and exports while/after landing.
    log = client.get(f"/api/mission/{mission_id}/log").json()
    assert log["mission_id"] == mission_id
    assert len(log["records"]) > 10
    assert log["totals"]["distance_m"] > 0
    csv_export = client.get(f"/api/mission/{mission_id}/export", params={"format": "csv"})
    assert csv_export.status_code == 200
    assert csv_export.headers["content-type"].startswith("text/csv")
    assert len(csv_export.content) > 100
    geojson_export = client.get(
        f"/api/mission/{mission_id}/export", params={"format": "geojson"}
    )
    assert geojson_export.status_code == 200
    assert geojson_export.headers["content-type"].startswith("application/geo+json")

    # Landed means DONE/FAILED, or already cleared to idle (at 100x the
    # runner clears within milliseconds of touchdown, before the next poll).
    def _landed() -> bool:
        body = client.get("/api/mission/status").json()
        return body.get("state") in (
            MissionState.DONE.value,
            MissionState.FAILED.value,
        ) or body.get("status") == "idle"

    assert _wait_until(_landed, timeout_s=90.0), "mission did not land after return-home"
    assert _wait_until(lambda: api_module._RUNNER.mission is None, timeout_s=20.0)
    # Idle alone is not proof: the log must end in a terminal state.
    terminal_log = client.get(f"/api/mission/{mission_id}/log").json()
    assert terminal_log["records"][-1]["state"] in (
        MissionState.DONE.value,
        MissionState.FAILED.value,
    )

    # The used approval cannot start a second mission.
    again = client.post(
        "/api/mission/start",
        json={"plan_id": preview["plan"]["id"], "approval_id": preview["approval_id"]},
    )
    assert again.status_code == 403


def test_ws_refuses_foreign_origin(client: TestClient) -> None:
    with client.websocket_connect(
        "/ws/telemetry", headers={"origin": "http://evil.example"}
    ) as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()

# ---------------------------------------------------------------------------
# Round-2 step 4 completion: AI endpoint errors stay HTTP, never 500s
# ---------------------------------------------------------------------------
def test_ai_plan_maps_advisor_failure_to_503(client, monkeypatch) -> None:
    """A dead/degraded model must surface as 503 + fallback guidance, not an
    unhandled 500 (found live: NVIDIA returned 400 for a degraded model and
    the endpoint crashed instead of answering 503)."""
    from app.autonomy import ai_advisor as advisor_module

    class _DeadAdvisor:
        async def plan_from_text(self, *args, **kwargs):
            raise advisor_module.AIError("NVIDIA request rejected: HTTP 400")

    monkeypatch.setattr(api_module, "_advisor", lambda: _DeadAdvisor())
    response = client.post("/api/ai/plan", json={"text": "spray demo", "field_id": "demo"})
    assert response.status_code == 503, response.text
    body = response.json()
    assert body["detail"]["error"] == "AI unavailable"
    assert "fallback" in body["detail"]
