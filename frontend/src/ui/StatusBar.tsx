import type { HudState } from "../types";

export function StatusBar({ hud }: { hud: HudState }) {
  return (
    <div id="st">
      Mode: <b>{hud.mode}</b> | Alt: {hud.altitude.toFixed(1)}m
      <br />
      Detected: {hud.detected} | Treated: {hud.treated} | Total infected: {hud.totalInfected}
    </div>
  );
}