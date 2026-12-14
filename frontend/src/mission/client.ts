import { API_BASE, apiGet, apiPost } from "../api";
import type {
  AiPlanDraft,
  AiSummary,
  FieldDef,
  LogResponse,
  MissionStatus,
  PlanResponse,
  Telemetry,
} from "./types";

export type PlanMode = "full_coverage" | "spot_spray" | "survey";

export interface PlanRequest {
  field_id: string;
  mode: PlanMode;
  rate_l_per_ha: number;
  swath_m: number;
  speed_mps: number;
  skip_zones?: string[];
  targets?: Array<[number, number]>;
}

export interface StartResponse {
  mission_id: string;
  state: string;
  message?: string;
  note?: string;
}

export type ControlAction = "pause" | "resume" | "stop" | "return-home";

export function parseTargets(raw: string): Array<[number, number]> {
  // One "x,y" (or "x y") pair per line; ";" also separates pairs.  Lines
  // without two finite numbers are skipped.
  const targets: Array<[number, number]> = [];
  for (const line of raw.split(/[\n;]+/)) {
    const parts = line.trim().split(/[\s,]+/).filter((part) => part.length > 0);
    if (parts.length < 2) continue;
    const x = Number(parts[0]);
    const y = Number(parts[1]);
    if (Number.isFinite(x) && Number.isFinite(y)) targets.push([x, y]);
  }
  return targets;
}

const TERMINAL_STATES = new Set([
  "DONE",
  "FAILED",
  "ABORT_RTL",
  "EMERGENCY_LAND",
  "LANDING",
]);

export function isTerminalState(state: string | undefined): boolean {
  return state !== undefined && TERMINAL_STATES.has(state);
}

export function isFinalState(state: string | undefined): boolean {
  // DONE/FAILED end the mission; ABORT_RTL/EMERGENCY_LAND/LANDING still fly
  // (and still change the outcome), so the panel keeps polling through them.
  return state === "DONE" || state === "FAILED";
}

export function formatOutcome(outcome: string | undefined): string {
  if (!outcome) return "Not finished";
  const words = outcome.replace(/_/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function windFromTelemetry(telemetry: Telemetry | null | undefined): number | null {
  const raw = telemetry?.extra?.["wind_speed_mps"];
  const value = typeof raw === "string" ? Number(raw) : (raw as number | undefined);
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export interface VoiceCue {
  key: string;
  vars?: Record<string, string>;
}

/** Voice line for an operator control action (spoken when the action lands). */
export function voiceKeyForControl(action: ControlAction): string {
  if (action === "pause") return "mission_pause";
  if (action === "resume") return "mission_resume";
  if (action === "stop") return "mission_stop";
  return "mission_home";
}

/**
 * Voice line for an autonomously finished mission, with the coverage for the
 * {cov} slot.  The caller speaks it once when the mission finishes on its
 * own; operator stop/return-home already spoke their own lines.
 */
export function voiceCueForOutcome(
  outcome: string | undefined,
  coveragePct: number | undefined,
): VoiceCue {
  const cov = String(Math.round(coveragePct ?? 0));
  if (outcome === "completed") return { key: "mission_done", vars: { cov } };
  if (outcome === "failed" || outcome === "incomplete") return { key: "mission_fail" };
  return { key: "mission_early", vars: { cov } };
}

export interface AiFormFill {
  mode: PlanMode | null;
  rate_l_per_ha: number | null;
  note: string;
}

const AI_ACTIONS: Record<string, PlanMode> = {
  spray_full: "full_coverage",
  full_coverage: "full_coverage",
  spot_spray: "spot_spray",
  survey: "survey",
};

/** Map an AI plan draft onto the planner form (unknown actions fill nothing). */
export function applyAiDraft(draft: AiPlanDraft): AiFormFill {
  const mode = AI_ACTIONS[draft.action] ?? null;
  const rate = typeof draft.rate_l_per_ha === "number" ? draft.rate_l_per_ha : null;
  const filled = [
    mode ? `mode ${mode}` : null,
    rate !== null ? `rate ${rate}` : null,
  ].filter((part): part is string => part !== null);
  return {
    mode,
    rate_l_per_ha: rate,
    note:
      filled.length > 0
        ? `AI draft applied: ${filled.join(", ")}.${draft.notes ? ` ${draft.notes}` : ""}`
        : "AI draft had nothing usable; the form is unchanged.",
  };
}

/** True once a status poll has failed: the banner shows within one interval. */
export function connectionLost(consecutiveFailures: number): boolean {
  return consecutiveFailures >= 1;
}

export const missionApi = {
  fields: () => apiGet<FieldDef[]>("/api/fields"),
  plan: (body: PlanRequest) => apiPost<PlanResponse>("/api/mission/plan", body),
  aiPlan: (text: string, fieldId: string) =>
    apiPost<AiPlanDraft>("/api/ai/plan", { text, field_id: fieldId }),
  aiSummary: (missionId: string) => apiGet<AiSummary>(`/api/ai/summary/${missionId}`),
  start: (planId: string, approvalId: string) =>
    apiPost<StartResponse>("/api/mission/start", { plan_id: planId, approval_id: approvalId }),
  status: async (): Promise<MissionStatus | null> => {
    const data = await apiGet<MissionStatus | { status: "idle"; mission: null }>("/api/mission/status");
    if (data && typeof data === "object" && "mission_id" in data) return data as MissionStatus;
    return null;
  },
  control: (action: ControlAction) => apiPost<MissionStatus>(`/api/mission/${action}`, {}),
  log: (missionId: string) => apiGet<LogResponse>(`/api/mission/${missionId}/log`),
  exportUrl: (missionId: string, format: "csv" | "geojson") =>
    `${API_BASE}/api/mission/${missionId}/export?format=${format}`,
};
