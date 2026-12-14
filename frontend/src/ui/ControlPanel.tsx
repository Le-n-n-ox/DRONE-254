import { useEffect, useRef, useState } from "react";
import type { GameMode, HudState } from "../types";

interface ControlPanelProps {
  hud: HudState;
  onMode: (mode: GameMode) => void;
  onDroneCount: (count: number) => void;
  onToggleSound: () => void;
  onToggleVoice: () => void;
  onConnectJoystick: () => void;
  onCycleQuality: () => void;
}

const MODES: Array<{ mode: GameMode; label: string }> = [
  { mode: "MANUAL", label: "Manual" },
  { mode: "AUTO", label: "Auto Scan" },
  { mode: "AUTOMATION", label: "Automation (Scan+Spray)" },
  { mode: "COMPARE", label: "Drone vs Tractor" },
];

export function ControlPanel({
  hud,
  onMode,
  onDroneCount,
  onToggleSound,
  onToggleVoice,
  onConnectJoystick,
  onCycleQuality,
}: ControlPanelProps) {
  return (
    <>
      <button type="button" onClick={onConnectJoystick}>
        Connect Joystick (USB)
      </button>
      <br />
      {MODES.map(({ mode, label }) => (
        <button
          type="button"
          key={mode}
          onClick={() => onMode(mode)}
          style={{ fontWeight: hud.mode === mode ? "bold" : "normal" }}
        >
          {label}
        </button>
      ))}
      <br />
      Drones: <DroneCountInput value={hud.droneCount} onChange={onDroneCount} />{" "}
      <button type="button" onClick={onToggleSound}>
        Sound: {hud.soundOn ? "ON" : "OFF"}
      </button>{" "}
      <button type="button" onClick={onToggleVoice}>
        Sauti (Voice): {hud.voiceOn ? "ON" : "OFF"}
      </button>{" "}
      <button type="button" onClick={onCycleQuality}>
        Quality: {hud.quality === "high" ? "High" : "Low"}
      </button>
      <div className="keys">
        Keys: WASD move, Q/E alt, Left/Right arrows yaw, SPACE / joystick button = spray
        (Manual), M cycle mode
      </div>
    </>
  );
}

function DroneCountInput({
  value,
  onChange,
}: {
  value: number;
  onChange: (count: number) => void;
}) {
  const [draft, setDraft] = useState(String(value));
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (document.activeElement !== inputRef.current) setDraft(String(value));
  }, [value]);

  const commit = () => {
    const parsed = Number(draft);
    if (Number.isFinite(parsed)) onChange(parsed);
  };

  return (
    <input
      ref={inputRef}
      id="nd"
      type="number"
      min={1}
      max={50}
      value={draft}
      style={{ width: "50px" }}
      onChange={(event) => setDraft(event.target.value)}
      onBlur={commit}
      onKeyDown={(event) => {
        if (event.key === "Enter") commit();
      }}
    />
  );
}
