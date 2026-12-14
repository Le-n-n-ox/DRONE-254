import { API_BASE, apiGet, apiPost } from "../api";
import type { FieldDef, LogResponse, MissionStatus, PlanResponse } from "./types";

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
  const targets: Array<[number, number]> = [];
  for (const line of raw.split(/[\n,;/]+/)) {
    const parts = line.trim().split(/\s+/);
    if (parts.length < 2) continue;
    const x = Number(parts[0]);
    const y = Number(parts[1]);
    if (Number.isFinite(x) && Number.isFinite(y)) targets.push([x, y]);
  }
  return targets;
}

export const missionApi = {
  fields: () => apiGet<FieldDef[]>("/api/fields"),
  plan: (body: PlanRequest) => apiPost<PlanResponse>("/api/mission/plan", body),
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
