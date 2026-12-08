import type { CompareStats } from "../types";

export function ComparePanel({ stats }: { stats: CompareStats | null }) {
  if (!stats) return null;
  const { droneCount, droneTargeted, tractorSquashed, tractorCo2, finished } = stats;

  return (
    <div id="cmp" className="visible">
      <div className="cmp-row">
        <b style={{ color: "#0ff" }}>
          DRONE x{droneCount}
        </b>
        <div>
          Crops squashed: <b style={{ color: "#0f0" }}>0</b>
        </div>
        <div>
          CO2 emitted: <b style={{ color: "#0f0" }}>0.00 kg</b> (electric)
        </div>
        <div>
          Spraying: targeted only ({droneTargeted} plants)
        </div>
        <div>Soil compaction: none</div>
      </div>
      <div className="cmp-row">
        <b style={{ color: "#fa0" }}>TRACTOR</b>
        <div>
          Crops squashed: <b style={{ color: "#f44" }}>{tractorSquashed}</b>
        </div>
        <div>
          CO2 emitted: <b style={{ color: "#f44" }}>{tractorCo2.toFixed(2)} kg</b> (diesel)
        </div>
        <div>Spraying: blanket, whole field</div>
        <div>
          Soil compaction: heavy (wheel tracks)
          {finished ? <b> FINISHED</b> : null}
        </div>
      </div>
    </div>
  );
}