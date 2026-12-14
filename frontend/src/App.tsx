import { useEffect, useRef, useState } from "react";
import { Game, type GameApi } from "./game/Game";
import { INITIAL_HUD, type HudState } from "./types";
import { ComparePanel } from "./ui/ComparePanel";
import { ControlPanel } from "./ui/ControlPanel";
import { LogPanel } from "./ui/LogPanel";
import { MpesaPanel } from "./ui/MpesaPanel";
import { StatusBar } from "./ui/StatusBar";
import { Subtitle } from "./ui/Subtitle";
import { MissionControl } from "./mission/MissionControl";
import "./styles.css";

export default function App() {
  const hostRef = useRef<HTMLDivElement>(null);
  const [game, setGame] = useState<GameApi | null>(null);
  const [hud, setHud] = useState<HudState>(INITIAL_HUD);
  const [subtitle, setSubtitle] = useState({ text: "", visible: false });
  const [missionOpen, setMissionOpen] = useState(false);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const created = new Game(host, {
      onHud: (next) => setHud(next),
      onSubtitle: (text, visible) => setSubtitle({ text, visible }),
    });
    setGame(created);
    return () => {
      setGame(null);
      created.dispose();
    };
  }, []);

  return (
    <div className="app">
      <div className="canvas-host" ref={hostRef} />
      <div id="ui">
        <button
          type="button"
          id="mission-open"
          className="mission-open"
          onClick={() => setMissionOpen(true)}
        >
          Mission Control
        </button>
        <ControlPanel
          hud={hud}
          onMode={(mode) => game?.setMode(mode)}
          onDroneCount={(count) => game?.setDroneCount(count)}
          onToggleSound={() => game?.toggleSound()}
          onToggleVoice={() => game?.toggleVoice()}
          onConnectJoystick={() => {
            void game?.connectJoystick();
          }}
          onCycleQuality={() => game?.cycleQuality()}
        />
        <MpesaPanel game={game} />
        <StatusBar hud={hud} />
        <LogPanel lines={hud.log} />
      </div>
      <Subtitle text={subtitle.text} visible={subtitle.visible} />
      <ComparePanel stats={hud.compare} />
      {missionOpen ? (
        <MissionControl
          onClose={() => setMissionOpen(false)}
          onSpeak={(key, vars) => game?.say(key, { p: 2, vars })}
          game={game}
        />
      ) : null}
    </div>
  );
}
