"""NVIDIA AI assistant for DRONE 254.

The model only *drafts* a plan or writes a report. It never commands the drone:
flying, spraying and safety remain ordinary tested code, and a human approves
every plan before the vehicle moves.

Rules implemented here:
  * NVIDIA_API_KEY / BASE_URL / MODEL_ID are read through ``app.config`` and
    re-read on every call; the key is never logged, returned or cached in the
    browser.
  * 20 s timeout, one retry on 429/5xx/timeout with a short backoff, never on
    other 4xx.
  * ``content=None`` or empty content is a failure, never an empty answer.
  * ``json`` fences are stripped before parsing; invalid JSON is a failure.
  * A per-hour call cap (default 30) stops runaway use.
  * Only status code and timing are logged.
  * Nothing in this module is awaited by the mission runner or safety guard.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections import deque
from typing import Any, Awaitable, Callable, Iterable, Sequence

import httpx

from .. import config
from .models import FlightLogTotals, MissionSummary

log = logging.getLogger("drone254.ai")

Timeout = float
Sleep = Callable[[float], Awaitable[None]]


class AIError(RuntimeError):
    """Base class for assistant failures. Messages never contain the key."""


class AIUnavailable(AIError):
    """No key / base URL / model configured, or the hourly cap is reached."""


class AIResponseInvalid(AIError):
    """The model returned something we cannot use (bad JSON/shape/content=None)."""


class AIRateLimit(AIError):
    """The provider asked us to slow down after the single retry."""




def _strip_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if lines and lines[0].lstrip().startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        stripped = "\n".join(lines).strip()
    return stripped


def parse_json_content(content: str | None) -> dict[str, Any]:
    """Parse model output, tolerating ```json fences. Raises AIResponseInvalid."""
    if content is None:
        raise AIResponseInvalid("model returned content=None (reasoning model)")
    if not isinstance(content, str):
        raise AIResponseInvalid("model returned non-string content")
    cleaned = _strip_fences(content)
    if not cleaned:
        raise AIResponseInvalid("model returned empty content")
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise AIResponseInvalid(f"model returned invalid JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise AIResponseInvalid("model JSON is not an object")
    return data


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def validate_plan_draft(
    data: dict[str, Any],
    *,
    allowed_fields: Iterable[str],
    allowed_zones: Iterable[str],
    rate_bounds: tuple[float, float],
) -> dict[str, Any]:
    """Strictly validate a plan draft and clamp the rate.

    Rejects unknown fields (including unknown action/field/zone) with a clear
    message, so the model cannot invent a field or spray a zone by name.
    """
    allowed_fields = set(allowed_fields)
    allowed_zones = set(allowed_zones)
    known = {"action", "field_id", "rate_l_per_ha", "skip_zones", "notes"}
    unknown = sorted(set(data) - known)
    if unknown:
        raise AIResponseInvalid(f"unknown fields in model output: {unknown}")

    action = data.get("action")
    if action not in {"survey", "spray_full", "spot_spray"}:
        raise AIResponseInvalid(f"unknown action: {action!r}")
    field_id = data.get("field_id")
    if not isinstance(field_id, str) or not field_id:
        raise AIResponseInvalid("field_id must be a non-empty string")
    if field_id not in allowed_fields:
        raise AIResponseInvalid(f"unknown field_id: {field_id!r}")

    skip_zones = data.get("skip_zones", [])
    if skip_zones is None:
        skip_zones = []
    if not isinstance(skip_zones, list) or not all(isinstance(z, str) for z in skip_zones):
        raise AIResponseInvalid("skip_zones must be a list of zone names")
    unknown_zones = sorted(set(skip_zones) - allowed_zones)
    if unknown_zones:
        raise AIResponseInvalid(f"unknown no-spray zone(s): {unknown_zones}")

    rate = data.get("rate_l_per_ha")
    low, high = rate_bounds
    if rate is None:
        rate = (low + high) / 2.0
    if isinstance(rate, bool) or not isinstance(rate, (int, float)):
        raise AIResponseInvalid("rate_l_per_ha must be a number")
    if not math.isfinite(float(rate)):
        raise AIResponseInvalid("rate_l_per_ha must be finite")
    rate = _clamp(float(rate), low, high)

    notes = data.get("notes", "")
    if notes is None:
        notes = ""
    if not isinstance(notes, str):
        raise AIResponseInvalid("notes must be a string")

    return {
        "action": action,
        "field_id": field_id,
        "rate_l_per_ha": round(rate, 4),
        "skip_zones": sorted(set(skip_zones)),
        "notes": notes[:2000],
    }


def validate_summary(summary: MissionSummary, totals: FlightLogTotals) -> list[str]:
    """Check the report shape AND that every number equals the flight log.

    Returns a list of problems (empty means valid). The AI cannot make up numbers.
    """
    problems: list[str] = []
    for field in ("headline", "en", "sw"):
        if not isinstance(getattr(summary, field), str) or not getattr(summary, field).strip():
            problems.append(f"{field} must be a non-empty string")
    if not isinstance(summary.warnings, list) or not all(isinstance(w, str) for w in summary.warnings):
        problems.append("warnings must be a list of strings")
    checks = {
        "area_ha": totals.area_ha,
        "litres_l": totals.litres_l,
        "duration_min": totals.duration_min,
        "plants_treated": totals.plants_treated,
        "refills": totals.refills,
    }
    for name, expected in checks.items():
        actual = getattr(summary.stats, name)
        if isinstance(actual, bool) or not isinstance(actual, (int, float)):
            problems.append(f"stats.{name} must be a number")
        elif not math.isclose(float(actual), float(expected), rel_tol=0.0, abs_tol=1e-9):
            problems.append(f"stats.{name}={actual!r} does not match flight log {expected!r}")
    if summary.stats.final_state != totals.final_state:
        problems.append("stats.final_state does not match the flight log")
    return problems


def template_summary(totals: FlightLogTotals, *, note: str = "") -> MissionSummary:
    """Plain-language report built from the flight log (used when the AI fails)."""
    headline = f"Mission {totals.final_state}: {totals.area_ha:.2f} ha sprayed with {totals.litres_l:.1f} L"
    en = (
        f"The drone covered {totals.area_ha:.2f} hectares in {totals.duration_min:.1f} minutes "
        f"and used {totals.litres_l:.1f} litres. It treated {totals.plants_treated} plants, "
        f"made {totals.refills} refill(s), flew {totals.distance_m:.0f} m, and the lowest "
        f"battery reading was {totals.min_battery_pct:.0f}%."
    )
    if totals.coverage_pct > 0:
        left_pct = max(0.0, 100.0 - totals.coverage_pct)
        left_ha = totals.area_ha * left_pct / 100.0
        en += (
            f" Spray coverage was {totals.coverage_pct:.1f}%; "
            f"{left_ha:.2f} hectares ({left_pct:.1f}%) was left unsprayed."
        )
    if totals.battery_swaps > 0:
        en += f" The battery was swapped {totals.battery_swaps} time(s)."
    sw = (
        f"Drone ilikufunga {totals.area_ha:.2f} hektaare katika dakika {totals.duration_min:.1f} "
        f"iliitumia {totals.litres_l:.1f} litra. Ilipanga {totals.plants_treated} mazao, "
        f"akifanya {totals.refills} vifurushi, na ilipanda kwa {totals.distance_m:.0f} m."
    )
    warnings = [note] if note else []
    return MissionSummary(
        headline=headline,
        en=en,
        sw=sw,
        stats=totals,
        warnings=warnings,
        ai_generated=False,
    )


class AIAdvisor:
    """Thin, retrying client for the OpenAI-compatible NVIDIA chat endpoint."""

    def __init__(
        self,
        http: httpx.AsyncClient | None = None,
        *,
        sleep: Sleep = asyncio.sleep,
        timeout_s: float = 20.0,
        max_calls_per_hour: int = 30,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = http
        self._sleep = sleep
        self._timeout_s = timeout_s
        self._max_calls = max(0, max_calls_per_hour)
        self._clock = clock
        self._calls: deque[float] = deque()
        self.last_status: int | None = None
        self.last_ms: int | None = None

    # -- helpers ---------------------------------------------------------
    def _settings(self) -> tuple[str, str, str, int]:
        return config.nvidia_settings()

    def _cap_reached(self) -> bool:
        if self._max_calls <= 0:
            return True
        now = self._clock()
        while self._calls and now - self._calls[0] > 3600:
            self._calls.popleft()
        return len(self._calls) >= self._max_calls

    def _record_call(self) -> None:
        self._calls.append(self._clock())

    async def _chat(self, messages: Sequence[dict[str, str]], *, max_tokens: int = 1200) -> str:
        key, base, model, cap = self._settings()
        if not key:
            raise AIUnavailable("NVIDIA_API_KEY is not configured")
        if not base or not model:
            raise AIUnavailable("NVIDIA_BASE_URL / NVIDIA_MODEL_ID are not configured")
        if self._cap_reached():
            raise AIUnavailable("NVIDIA_MAX_CALLS_PER_HOUR reached")

        self._record_call()
        if base.endswith("/chat/completions"):
            url = base
        elif base.endswith("/v1"):
            url = f"{base}/chat/completions"
        else:
            url = f"{base}/v1/chat/completions"
        payload = {
            "model": model,
            "messages": list(messages),
            "temperature": 0.2,
            "max_tokens": max_tokens,
        }
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        client = self._http or httpx.AsyncClient(timeout=self._timeout_s)
        own_client = self._http is None
        started = time.perf_counter()
        tried = 0
        try:
            while True:
                tried += 1
                try:
                    resp = await client.post(url, json=payload, headers=headers)
                except httpx.TimeoutException as exc:
                    if tried <= 1:
                        await self._sleep(1.0)
                        continue
                    raise AIError("NVIDIA request timed out") from exc
                except httpx.HTTPError as exc:
                    if tried <= 1:
                        await self._sleep(1.0)
                        continue
                    raise AIError(f"NVIDIA request failed: {type(exc).__name__}") from exc

                self.last_status = resp.status_code
                self.last_ms = int((time.perf_counter() - started) * 1000)
                if resp.status_code == 429 or 500 <= resp.status_code < 600:
                    if tried <= 1:
                        log.info("nvidia retry status=%s ms=%d", resp.status_code, self.last_ms)
                        await self._sleep(1.5)
                        continue
                    if resp.status_code == 429:
                        raise AIRateLimit("NVIDIA rate limit after retry")
                    raise AIError(f"NVIDIA server error {resp.status_code}")
                if resp.status_code >= 400:
                    # Other 4xx: never retry. Do not echo the body (may echo input).
                    raise AIError(f"NVIDIA request rejected: HTTP {resp.status_code}")
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise AIError("NVIDIA returned invalid JSON") from exc
                try:
                    content = data["choices"][0]["message"]["content"]
                except (KeyError, IndexError, TypeError) as exc:
                    raise AIError("NVIDIA response has no choices[0].message.content") from exc
                if content is None:
                    raise AIError("model returned content=None")
                if not isinstance(content, str) or not content.strip():
                    raise AIError("model returned empty content")
                return content
        finally:
            if own_client:
                await client.aclose()

    # -- features --------------------------------------------------------
    async def plan_from_text(
        self,
        text: str,
        *,
        field_id: str,
        allowed_fields: Iterable[str],
        allowed_zones: Iterable[str],
        rate_bounds: tuple[float, float] = (2.0, 40.0),
    ) -> dict[str, Any]:
        """Turn a farmer sentence into a strict, clamped plan draft (no flight)."""
        if not text or not text.strip():
            raise AIResponseInvalid("empty request")
        fields = list(allowed_fields)
        zones = list(allowed_zones)
        messages = [
            {
                "role": "system",
                "content": (
                    "You turn a farmer's request into a spraying plan draft. "
                    "Reply with JSON only, no markdown, using exactly these keys: "
                    'action ("survey" | "spray_full" | "spot_spray"), field_id, '
                    "rate_l_per_ha (number), skip_zones (list of zone names), notes (string). "
                    f"Allowed field_id values: {', '.join(fields) or '(none)'}. "
                    f"Allowed no-spray zone names: {', '.join(zones) or '(none)'}. "
                    f"Rate must be between {rate_bounds[0]:g} and {rate_bounds[1]:g} L/ha. "
                    "Never invent a field or a zone. If the request is ambiguous, choose the "
                    "safest interpretation: spray_full for the whole field, spot_spray only when "
                    "specific plants are named."
                ),
            },
            {"role": "user", "content": text.strip()[:4000]},
        ]
        raw = await self._chat(messages)
        data = parse_json_content(raw)
        return validate_plan_draft(
            data,
            allowed_fields=fields,
            allowed_zones=zones,
            rate_bounds=rate_bounds,
        )

    async def summary_from_totals(
        self,
        totals: FlightLogTotals,
        events: Sequence[str] = (),
    ) -> MissionSummary:
        """Write a plain-language report; fall back to a template on any failure."""
        messages = [
            {
                "role": "system",
                "content": (
                    "You write a short post-mission report for a farmer. Reply with JSON only, "
                    "no markdown, with exactly: headline (short), en (English paragraph), "
                    "sw (Swahili paragraph), stats {area_ha, litres, duration_min, plants_treated, "
                    "refills} and warnings (list of strings). Use ONLY the numbers provided; "
                    "never invent, round or estimate them."
                ),
            },
            {
                "role": "user",
                "content": (
                    "Flight log totals and events (no raw GPS): "
                    + json.dumps(
                        {
                            "area_ha": totals.area_ha,
                            "litres_l": totals.litres_l,
                            "duration_min": totals.duration_min,
                            "plants_treated": totals.plants_treated,
                            "refills": totals.refills,
                            "distance_m": totals.distance_m,
                            "min_battery_pct": totals.min_battery_pct,
                            "final_state": totals.final_state,
                            "events": list(events)[:50],
                        },
                        default=str,
                    )
                ),
            },
        ]
        try:
            raw = await self._chat(messages, max_tokens=900)
            data = parse_json_content(raw)
            stats_data = data.get("stats")
            if not isinstance(stats_data, dict):
                raise AIResponseInvalid("stats must be an object")
            try:
                stats = FlightLogTotals(
                    area_ha=float(stats_data["area_ha"]),
                    litres_l=float(stats_data["litres"]),
                    duration_min=float(stats_data["duration_min"]),
                    plants_treated=int(stats_data["plants_treated"]),
                    refills=int(stats_data["refills"]),
                    distance_m=float(stats_data.get("distance_m", totals.distance_m)),
                    min_battery_pct=float(stats_data.get("min_battery_pct", totals.min_battery_pct)),
                    final_state=str(stats_data.get("final_state", totals.final_state)),
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise AIResponseInvalid(f"stats missing or invalid: {exc}") from exc
            summary = MissionSummary(
                headline=str(data.get("headline", ""))[:500],
                en=str(data.get("en", ""))[:4000],
                sw=str(data.get("sw", ""))[:4000],
                stats=stats,
                warnings=[str(w) for w in data.get("warnings", []) if isinstance(w, (str, int, float))],
                ai_generated=True,
            )
            problems = validate_summary(summary, totals)
            if problems:
                raise AIResponseInvalid("; ".join(problems))
            return summary
        except AIError as exc:
            log.info("nvidia summary fallback reason=%s", type(exc).__name__)
            fallback = template_summary(totals, note="AI report unavailable; this report is from the flight log.")
            fallback.ai_generated = False
            return fallback


def make_advisor() -> AIAdvisor:
    """Advisor using the shared HTTP client (closed on app shutdown)."""
    return AIAdvisor()
