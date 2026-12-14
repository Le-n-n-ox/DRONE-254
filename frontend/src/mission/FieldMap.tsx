import { useEffect, useRef } from "react";
import { boundsOf, makeProjector } from "./mapProjection";
import type { FieldDef, PlanWaypoint } from "./types";

interface FieldMapProps {
  field: FieldDef;
  waypoints?: PlanWaypoint[];
  drone?: { x: number; y: number } | null;
  width?: number;
  height?: number;
  label?: string;
}

/** Top-down 2D map in metres: field, zones, home/refill, route, drone. No map tiles. */
export function FieldMap({ field, waypoints, drone, width = 320, height = 240, label }: FieldMapProps) {
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const points: Array<[number, number]> = [...field.boundary];
    for (const zone of field.no_spray_zones) {
      if (zone.polygon) points.push(...zone.polygon);
    }
    if (waypoints) for (const wp of waypoints) points.push([wp.x, wp.y]);
    const project = makeProjector(boundsOf(points), width, height);

    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = "#142114";
    ctx.fillRect(0, 0, width, height);

    const trace = (polygon: [number, number][]) => {
      ctx.beginPath();
      polygon.forEach(([x, y], index) => {
        const px = project.x(x);
        const py = project.y(y);
        if (index === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      ctx.closePath();
    };

    ctx.fillStyle = "#6b4a2b";
    trace(field.boundary);
    ctx.fill();
    ctx.strokeStyle = "#c9a86a";
    ctx.lineWidth = 2;
    ctx.stroke();

    for (const zone of field.no_spray_zones) {
      if (!zone.polygon) continue;
      trace(zone.polygon);
      ctx.fillStyle = "rgba(200, 40, 40, 0.65)";
      ctx.fill();
      ctx.strokeStyle = "#ff6666";
      ctx.lineWidth = 1;
      ctx.stroke();
      const [zx, zy] = zone.polygon[0] ?? [0, 0];
      ctx.fillStyle = "#ffb3b3";
      ctx.font = "10px sans-serif";
      ctx.fillText(zone.name, project.x(zx), project.y(zy) - 3);
    }

    if (waypoints && waypoints.length > 1) {
      ctx.lineWidth = 1;
      ctx.strokeStyle = "#8a8a8a";
      ctx.beginPath();
      waypoints.forEach((wp, index) => {
        const px = project.x(wp.x);
        const py = project.y(wp.y);
        if (index === 0) ctx.moveTo(px, py);
        else ctx.lineTo(px, py);
      });
      ctx.stroke();
      ctx.lineWidth = 3;
      ctx.strokeStyle = "#4caf50";
      ctx.beginPath();
      let pen = false;
      waypoints.forEach((wp, index) => {
        const px = project.x(wp.x);
        const py = project.y(wp.y);
        if (wp.spray && index > 0) {
          if (!pen) {
            const prev = waypoints[index - 1]!;
            ctx.moveTo(project.x(prev.x), project.y(prev.y));
            pen = true;
          }
          ctx.lineTo(px, py);
        } else {
          pen = false;
        }
      });
      ctx.stroke();
    }

    const dot = (x: number, y: number, color: string, text: string) => {
      const px = project.x(x);
      const py = project.y(y);
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(px, py, 6, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#000";
      ctx.font = "bold 9px sans-serif";
      ctx.textAlign = "center";
      ctx.fillText(text, px, py + 3);
      ctx.textAlign = "left";
    };
    dot(field.home[0], field.home[1], "#4caf50", "H");
    if (field.refill) dot(field.refill[0], field.refill[1], "#42a5f5", "R");

    if (drone) {
      const px = project.x(drone.x);
      const py = project.y(drone.y);
      ctx.fillStyle = "#ffffff";
      ctx.beginPath();
      ctx.arc(px, py, 5, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = "#ffeb3b";
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(px, py, 8, 0, Math.PI * 2);
      ctx.stroke();
    }
  }, [field, waypoints, drone, width, height]);

  return (
    <div className="mission-map">
      {label ? <div className="mission-meta">{label}</div> : null}
      <canvas ref={ref} width={width} height={height} role="img" aria-label={label ?? "Field map"} />
    </div>
  );
}
