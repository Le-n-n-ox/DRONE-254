import { useEffect, useRef, useState } from "react";
import { Game, type GameApi } from "./game/Game";
import { INITIAL_HUD, type HudState } from "./types";
import { ComparePanel } from "./ui/ComparePanel";
import { ControlPanel } from "./ui/ControlPanel";
import { LogPanel } from "./ui/LogPanel";
import { MpesaPanel } from "./ui/MpesaPanel";
import { StatusBar } from "./ui/StatusBar";
import { Subtitle } from "./ui/Subtitle";
import "./styles.css";

export default function App() {
  const hostRef = useRef<HTMLDivElement>(null);
  const [game, setGame] = useState<GameApi | null>(null);
  const [hud, setHud] = useState<HudState>(INITIAL_HUD);
  const [subtitle, setSubtitle] = useState({ text: "", visible: false });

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
        <ControlPanel
          hud={hud}
          onMode={(mode) => game?.setMode(mode)}
          onDroneCount={(count) => game?.setDroneCount(count)}
          onToggleSound={() => game?.toggleSound()}
          onToggleVoice={() => game?.toggleVoice()}
          onConnectJoystick={() => {
            void game?.connectJoystick();
          }}
        />
        <MpesaPanel game={game} />
        <StatusBar hud={hud} />
        <LogPanel lines={hud.log} />
      </div>
      <Subtitle text={subtitle.text} visible={subtitle.visible} />
      <ComparePanel stats={hud.compare} />
    </div>
  );
}
