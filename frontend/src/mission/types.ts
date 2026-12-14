export interface Telemetry {
  x: number;
  y: number;
  z: number;
  battery_pct: number;
  tank_l?: number;
  pump_on?: boolean;
  armed?: boolean;
  speed_mps?: number;
  link_age_s?: number;
  gps_fix?: boolean;
  gps_satellites?: number;
  extra?: Record<string, unknown>;
}

export interface MissionTotals {
  area_ha: number;
  litres_l: number;
  duration_min: number;
  distance_m: number;
  plants_treated?: number;
  refills?: number;
  battery_swaps?: number;
  coverage_pct?: number;
  min_battery_pct: number;
  final_state: string;
  [key: string]: unknown;
}

export interface MissionStatus {
  mission_id?: string;
  state: string;
  plan_id?: string;
  field_id?: string;
  progress_pct: number;
  telemetry?: Telemetry | null;
  totals?: MissionTotals | null;
  safety_events?: string[];
  message?: string;
  outcome?: string;
}

export interface PlanWaypoint {
  x: number;
  y: number;
  z: number;
  spray: boolean;
  leg_id: number;
}

export interface MissionPlan {
  id: string;
  mode: string;
  field_id: string;
  waypoints: PlanWaypoint[];
  litres_l: number;
  distance_m: number;
  duration_s: number;
  refills: number;
  battery_swaps: number;
}

export interface PlanResponse {
  plan: MissionPlan;
  approval_id: string;
  approval_expires_in_s: number;
  note?: string;
}

export interface FieldDef {
  id: string;
  name: string;
  boundary: [number, number][];
  no_spray_zones: Array<{ name: string; kind?: string; polygon?: [number, number][] }>;
  home: [number, number];
  refill?: [number, number] | null;
}

export interface LogResponse {
  mission_id: string;
  records: unknown[];
  totals: MissionTotals;
}

export interface AiPlanDraft {
  action: string;
  field_id?: string;
  rate_l_per_ha?: number;
  skip_zones?: string[];
  notes?: string;
}

export interface AiSummary {
  headline: string;
  en: string;
  sw: string;
  stats: Record<string, number>;
  warnings: string[];
}
