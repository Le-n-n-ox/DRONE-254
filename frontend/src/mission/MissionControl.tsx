import { useCallback, useEffect, useRef, useState } from "react";
import type { GameApi } from "../game/Game";
import {
  applyAiDraft,
  connectionLost,
  formatOutcome,
  isFinalState,
  isTerminalState,
  missionApi,
  parseTargets,
  voiceCueForOutcome,
  voiceKeyForControl,
  windFromTelemetry,
  type ControlAction,
  type PlanMode,
} from "./client";
import { FieldMap } from "./FieldMap";
import { missionToGame } from "./mapProjection";
import type { AiSummary, FieldDef, MissionStatus, MissionTotals, PlanResponse } from "./types";

interface MissionControlProps {
  onClose: () => void;
  onSpeak?: (key: string, vars?: Record<string, string>) => void;
  game?: GameApi | null;
}

const MODES: Array<{ value: PlanMode; label: string }> = [
  { value: "full_coverage", label: "Full coverage" },
  { value: "spot_spray", label: "Spot spray" },
  { value: "survey", label: "Survey" },
];

function message(error: unknown): string {
  if (error instanceof Error) return error.message;
  return String(error);
}

export function MissionControl({ onClose, onSpeak, game }: MissionControlProps) {
  const [fields, setFields] = useState<FieldDef[]>([]);
  const [fieldId, setFieldId] = useState("demo");
  const [mode, setMode] = useState<PlanMode>("full_coverage");
  const [rate, setRate] = useState("10");
  const [swath, setSwath] = useState("4");
  const [speed, setSpeed] = useState("4");
  const [targets, setTargets] = useState("");
  const [aiText, setAiText] = useState("");
  const [aiNote, setAiNote] = useState("");
  const [plan, setPlan] = useState<PlanResponse | null>(null);
  const [status, setStatus] = useState<MissionStatus | null>(null);
  const [log, setLog] = useState<{ count: number; totals: MissionTotals | null } | null>(null);
  const [summary, setSummary] = useState<AiSummary | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [failures, setFailures] = useState(0);
  const logMissionId = useRef<string | null>(null);
  const summaryMissionId = useRef<string | null>(null);
  const operatorEnded = useRef(false);
  const wasFinished = useRef(false);
  const routeWaypoints = useRef<PlanResponse["plan"]["waypoints"] | null>(null);
  const pauseRef = useRef(() => {});

  const active = Boolean(status?.mission_id) && !isTerminalState(status?.state);
  const polling = Boolean(status?.mission_id) && !isFinalState(status?.state);
  const selectedField = fields.find((field) => field.id === fieldId) ?? null;
  const statusField = fields.find((field) => field.id === status?.field_id) ?? null;
  const planField = fields.find((field) => field.id === plan?.plan.field_id) ?? null;

  const refresh = useCallback(async () => {
    try {
      const next = await missionApi.status();
      setStatus(next);
      setFailures(0);
      setError("");
      if (next?.mission_id && next.mission_id !== logMissionId.current) {
        logMissionId.current = next.mission_id;
        void missionApi
          .log(next.mission_id)
          .then((data) => setLog({ count: data.records.length, totals: data.totals }))
          .catch(() => {
            /* log is optional; the status still works */
          });
      }
    } catch (err) {
      setFailures((count) => count + 1);
      setError(message(err));
    }
  }, []);

  useEffect(() => {
    void missionApi
      .fields()
      .then(setFields)
      .catch(() => setError("Could not load fields from the backend."));
  }, []);

  useEffect(() => {
    if (!polling) return;
    const timer = window.setInterval(() => {
      void refresh();
    }, 2000);
    return () => window.clearInterval(timer);
  }, [polling, refresh]);

  const finished = Boolean(status) && isTerminalState(status?.state);
  useEffect(() => {
    // Announce an autonomous finish once; stop/return-home spoke already.
    if (finished && !wasFinished.current && !operatorEnded.current && status) {
      const cue = voiceCueForOutcome(status.outcome, status.totals?.coverage_pct);
      onSpeak?.(cue.key, cue.vars);
    }
    wasFinished.current = finished;
  }, [finished, status, onSpeak]);

  // Push live telemetry to the 3D scene; hide the ghost when no mission shows.
  useEffect(() => {
    if (!game) return;
    const tel = status?.telemetry;
    if (status?.mission_id && tel) {
      const [gx, gy, gz] = missionToGame(tel.x, tel.y, tel.z);
      game.setLivePose({ x: gx, y: gy, z: gz, pump: tel.pump_on ?? false });
    } else if (!status) {
      game.setLivePose(null);
    }
  }, [status, game]);

  // Fetch the AI report once per finished mission (missing AI stays silent).
  useEffect(() => {
    if (!finished || !status?.mission_id || summaryMissionId.current === status.mission_id) return;
    summaryMissionId.current = status.mission_id;
    void missionApi
      .aiSummary(status.mission_id)
      .then(setSummary)
      .catch(() => setSummary(null));
  }, [finished, status]);

  const handleControl = async (action: ControlAction) => {
    setBusy(true);
    setError("");
    try {
      await missionApi.control(action);
      if (action === "stop" || action === "return-home") operatorEnded.current = true;
      onSpeak?.(voiceKeyForControl(action));
      await refresh();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };
  pauseRef.current = () => void handleControl("pause");

  // Joystick button means PAUSE while a mission is live (and not game spray).
  useEffect(() => {
    if (!game) return;
    if (active) game.setJoystickButtonAction(() => pauseRef.current());
    else game.setJoystickButtonAction(null);
    return () => game.setJoystickButtonAction(null);
  }, [active, game]);

  useEffect(() => {
    const current = game;
    return () => {
      current?.setLivePose(null);
      current?.setLiveField(null);
      current?.setJoystickButtonAction(null);
    };
  }, [game]);

  const handlePlan = async () => {
    setBusy(true);
    setError("");
    setPlan(null);
    try {
      const next = await missionApi.plan({
        field_id: fieldId,
        mode,
        rate_l_per_ha: Number(rate),
        swath_m: Number(swath),
        speed_mps: Number(speed),
        targets: mode === "spot_spray" ? parseTargets(targets) : [],
      });
      setPlan(next);
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  const handleAi = async () => {
    if (!aiText.trim()) return;
    setBusy(true);
    setError("");
    setAiNote("");
    try {
      const draft = await missionApi.aiPlan(aiText.trim(), fieldId);
      const fill = applyAiDraft(draft);
      if (fill.mode) setMode(fill.mode);
      if (fill.rate_l_per_ha !== null) setRate(String(fill.rate_l_per_ha));
      setAiNote(fill.note);
    } catch (err) {
      setError(`AI plan failed: ${message(err)}`);
    } finally {
      setBusy(false);
    }
  };

  const handleStart = async () => {
    if (!plan) return;
    setBusy(true);
    setError("");
    try {
      await missionApi.start(plan.plan.id, plan.approval_id);
      routeWaypoints.current = plan.plan.waypoints;
      const field = fields.find((entry) => entry.id === plan.plan.field_id) ?? null;
      if (field) {
        game?.clearLiveTrail();
        game?.setLiveField(
          field.boundary.map(([x, y]) => {
            const [gx, , gz] = missionToGame(x, y, 0);
            return [gx, gz] as [number, number];
          }),
        );
      }
      setPlan(null);
      setSummary(null);
      summaryMissionId.current = null;
      operatorEnded.current = false;
      wasFinished.current = false;
      onSpeak?.("mission_start");
      await refresh();
    } catch (err) {
      setError(message(err));
    } finally {
      setBusy(false);
    }
  };

  const telemetry = status?.telemetry ?? null;
  const logTotals = log?.totals ?? null;
  const wind = windFromTelemetry(telemetry);
  const coverage = status?.totals?.coverage_pct;
  const safetyEvents = status?.safety_events ?? [];

  return (
    <div className="mission-backdrop" role="dialog" aria-label="Mission control">
      <div className="mission-panel" id="mission-panel">
        <div className="mission-header">
          <h2>Mission Control</h2>
          <button type="button" onClick={onClose} aria-label="Close mission control">
            Close
          </button>
        </div>

        {error ? (
          <div className="mission-error" role="alert">
            {error}
          </div>
        ) : null}
        {polling && connectionLost(failures) ? (
          <div className="mission-error" role="alert">
            Connection lost — retrying…
          </div>
        ) : null}

        {active && status ? (
          <>
            <div className="mission-state">
              <span className="mission-state-name">{status.state}</span>
              <span className="mission-progress">
                {Math.round(status.progress_pct ?? 0)}% of plan
              </span>
            </div>
            <div className="mission-bar">
              <div
                className="mission-bar-fill"
                style={{ width: `${Math.max(0, Math.min(100, status.progress_pct ?? 0))}%` }}
              />
            </div>
            <div className="mission-meta">
              <span>Field: {status.field_id ?? "-"}</span>
              <span>Plan: {status.plan_id ?? "-"}</span>
              {coverage !== undefined ? <span>Coverage: {coverage.toFixed(1)}%</span> : null}
            </div>
            {status.message ? <div className="mission-meta">{status.message}</div> : null}
            {safetyEvents.length > 0 ? (
              <div className="mission-safety" role="status">
                Safety: {safetyEvents.join(" · ")}
              </div>
            ) : null}
            {telemetry ? (
              <div className="mission-telemetry">
                <span>
                  X {telemetry.x.toFixed(1)} Y {telemetry.y.toFixed(1)} Z {telemetry.z.toFixed(1)} m
                </span>
                <span>Battery {telemetry.battery_pct.toFixed(0)}%</span>
                {telemetry.tank_l !== undefined ? <span>Tank {telemetry.tank_l.toFixed(2)} L</span> : null}
                {telemetry.pump_on !== undefined ? (
                  <span>Pump {telemetry.pump_on ? "ON" : "OFF"}</span>
                ) : null}
                {telemetry.speed_mps !== undefined ? (
                  <span>Speed {telemetry.speed_mps.toFixed(1)} m/s</span>
                ) : null}
                {telemetry.link_age_s !== undefined ? (
                  <span>Link {telemetry.link_age_s.toFixed(1)} s</span>
                ) : null}
                {telemetry.gps_satellites !== undefined ? (
                  <span>
                    GPS {telemetry.gps_fix === false ? "NO FIX" : `${telemetry.gps_satellites} sats`}
                  </span>
                ) : null}
                {wind !== null ? <span>Wind {wind.toFixed(1)} m/s</span> : null}
              </div>
            ) : (
              <div className="mission-meta">Waiting for telemetry…</div>
            )}
            {statusField ? (
              <FieldMap
                field={statusField}
                waypoints={routeWaypoints.current ?? undefined}
                drone={telemetry ? { x: telemetry.x, y: telemetry.y } : null}
                label="Live map (metres, north up)"
              />
            ) : null}
            {status.totals ? (
              <div className="mission-totals">
                Area {status.totals.area_ha.toFixed(3)} ha · Litres{" "}
                {status.totals.litres_l.toFixed(2)} L · Distance {status.totals.distance_m.toFixed(0)} m
              </div>
            ) : null}
            <div className="mission-buttons">
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleControl("pause")}
              >
                Pause
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleControl("resume")}
              >
                Resume
              </button>
              <button
                type="button"
                className="mission-danger"
                disabled={busy}
                onClick={() => void handleControl("stop")}
              >
                Stop (land)
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleControl("return-home")}
              >
                Return home
              </button>
            </div>
            <div className="mission-meta">
              Joystick: the button means PAUSE. The stick does nothing in a live mission.
            </div>
            <div className="mission-log">
              <div>
                Log records: {log ? log.count : "…"}&nbsp;
                {logTotals ? (
                  <>
                    (last totals: {logTotals.litres_l.toFixed(2)} L,{" "}
                    {logTotals.distance_m.toFixed(0)} m)
                  </>
                ) : null}
              </div>
              {status.mission_id ? (
                <div className="mission-links">
                  <a href={missionApi.exportUrl(status.mission_id, "csv")}>Download CSV</a>
                  <a href={missionApi.exportUrl(status.mission_id, "geojson")}>Download GeoJSON</a>
                </div>
              ) : null}
            </div>
          </>
        ) : finished && status ? (
          <>
            <div className="mission-state">
              <span className="mission-state-name">{status.state}</span>
              <span className="mission-progress">
                Mission {isFinalState(status.state) ? "finished" : "ending"}:{" "}
                {formatOutcome(status.outcome)}
              </span>
            </div>
            {status.message ? <div className="mission-meta">{status.message}</div> : null}
            {status.totals ? (
              <div className="mission-totals">
                Area {status.totals.area_ha.toFixed(3)} ha · Litres{" "}
                {status.totals.litres_l.toFixed(2)} L · Distance {status.totals.distance_m.toFixed(0)} m ·
                Coverage {(status.totals.coverage_pct ?? 0).toFixed(1)}% ·
                Min battery {status.totals.min_battery_pct.toFixed(0)}%
              </div>
            ) : null}
            {summary ? (
              <div className="mission-summary">
                <div className="mission-summary-head">{summary.headline}</div>
                <div>{summary.en}</div>
                <div className="mission-meta">{summary.sw}</div>
                {summary.warnings.length > 0 ? (
                  <div className="mission-safety" role="status">
                    {summary.warnings.join(" · ")}
                  </div>
                ) : null}
              </div>
            ) : null}
            <div className="mission-buttons">
              <button
                type="button"
                onClick={() => {
                  setStatus(null);
                  setLog(null);
                  setSummary(null);
                  summaryMissionId.current = null;
                  logMissionId.current = null;
                  operatorEnded.current = false;
                  wasFinished.current = false;
                  routeWaypoints.current = null;
                  game?.setLiveField(null);
                  game?.clearLiveTrail();
                }}
              >
                New mission
              </button>
            </div>
          </>
        ) : (
          <>
            <div className="mission-field">
              <label htmlFor="mission-field">Field</label>
              <select
                id="mission-field"
                value={fieldId}
                onChange={(event) => setFieldId(event.target.value)}
              >
                {fields.map((field) => (
                  <option key={field.id} value={field.id}>
                    {field.name} ({field.id})
                  </option>
                ))}
              </select>
            </div>
            {selectedField ? (
              <FieldMap field={selectedField} label="Field (metres, north up)" />
            ) : null}
            <div className="mission-ai">
              <label htmlFor="mission-ai-text">Ask AI to fill the form</label>
              <div className="mission-ai-row">
                <input
                  id="mission-ai-text"
                  type="text"
                  value={aiText}
                  placeholder="spray the whole demo field"
                  onChange={(event) => setAiText(event.target.value)}
                />
                <button type="button" id="mission-ai" disabled={busy} onClick={() => void handleAi()}>
                  {busy ? "Asking…" : "Ask AI"}
                </button>
              </div>
              {aiNote ? <div className="mission-meta">{aiNote}</div> : null}
            </div>
            <div className="mission-modes">
              {MODES.map((entry) => (
                <label key={entry.value} className="mission-mode">
                  <input
                    type="radio"
                    name="mission-mode"
                    checked={mode === entry.value}
                    onChange={() => setMode(entry.value)}
                  />
                  {entry.label}
                </label>
              ))}
            </div>
            <div className="mission-inputs">
              <label>
                Rate L/ha
                <input id="mission-rate" type="number" min={2} max={40} step={0.5} value={rate}
                  onChange={(event) => setRate(event.target.value)} />
              </label>
              <label>
                Swath m
                <input id="mission-swath" type="number" min={1} max={12} step={0.5} value={swath}
                  onChange={(event) => setSwath(event.target.value)} />
              </label>
              <label>
                Speed m/s
                <input id="mission-speed" type="number" min={1} max={10} step={0.5} value={speed}
                  onChange={(event) => setSpeed(event.target.value)} />
              </label>
            </div>
            {mode === "spot_spray" ? (
              <label className="mission-targets">
                Spot targets (x,y per line)
                <textarea id="mission-targets" value={targets} rows={4}
                  placeholder={"-20,-20\n20,-20"}
                  onChange={(event) => setTargets(event.target.value)} />
              </label>
            ) : null}
            <button type="button" id="mission-plan" disabled={busy} onClick={() => void handlePlan()}>
              {busy ? "Planning…" : "Plan mission"}
            </button>
            {plan && planField ? (
              <div className="mission-plan">
                <FieldMap
                  field={planField}
                  waypoints={plan.plan.waypoints}
                  label="Plan preview: grey route, green sprays"
                />
                <div>
                  Waypoints: {plan.plan.waypoints.length} · Litres: {plan.plan.litres_l.toFixed(2)} L ·
                  Distance: {plan.plan.distance_m.toFixed(0)} m · Duration:{" "}
                  {(plan.plan.duration_s / 60).toFixed(1)} min · Refills: {plan.plan.refills} ·
                  Battery swaps: {plan.plan.battery_swaps}
                </div>
                <div className="mission-meta">
                  Approval valid for {plan.approval_expires_in_s} s. Nothing flies until you start it.
                </div>
                <button type="button" id="mission-start" disabled={busy} onClick={() => void handleStart()}>
                  {busy ? "Starting…" : "Approve and start"}
                </button>
              </div>
            ) : null}
          </>
        )}

        <div className="mission-footnote">
          Simulation only: the backend flies its deterministic simulator, never real hardware.
        </div>
      </div>
    </div>
  );
}
