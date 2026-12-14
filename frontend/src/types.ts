export type GameMode = "MANUAL" | "AUTO" | "AUTOMATION" | "COMPARE";

export interface CompareStats {
  droneCount: number;
  droneSquashed: number;
  droneCo2: number;
  droneTargeted: number;
  tractorSquashed: number;
  tractorCo2: number;
  finished: boolean;
}

export interface HudState {
  mode: GameMode;
  altitude: number;
  detected: number;
  treated: number;
  totalInfected: number;
  droneCount: number;
  log: string[];
  compareVisible: boolean;
  compare: CompareStats | null;
  soundOn: boolean;
  voiceOn: boolean;
  joystickConnected: boolean;
  quality: "high" | "low";
}

export const INITIAL_HUD: HudState = {
  mode: "MANUAL",
  altitude: 8,
  detected: 0,
  treated: 0,
  totalInfected: 0,
  droneCount: 1,
  log: [],
  compareVisible: false,
  compare: null,
  soundOn: true,
  voiceOn: true,
  joystickConnected: false,
  quality: "low",
};