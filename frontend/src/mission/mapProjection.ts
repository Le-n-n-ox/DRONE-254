/** Pure math for the 2D mission map: projection and backend-to-game mapping. */

export interface MapBounds {
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
}

export interface Projector {
  /** Pixels per metre. */
  scale: number;
  /** Backend x (east) to canvas px. */
  x(x: number): number;
  /** Backend y (north) to canvas py (north is up). */
  y(y: number): number;
}

export function boundsOf(points: Array<readonly [number, number]>): MapBounds {
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const [x, y] of points) {
    if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (x > maxX) maxX = x;
    if (y > maxY) maxY = y;
  }
  if (!Number.isFinite(minX)) return { minX: -1, minY: -1, maxX: 1, maxY: 1 };
  if (maxX - minX < 1e-6) {
    minX -= 0.5;
    maxX += 0.5;
  }
  if (maxY - minY < 1e-6) {
    minY -= 0.5;
    maxY += 0.5;
  }
  return { minX, minY, maxX, maxY };
}

export function makeProjector(
  bounds: MapBounds,
  width: number,
  height: number,
  pad = 12,
): Projector {
  const midX = (bounds.minX + bounds.maxX) / 2;
  const midY = (bounds.minY + bounds.maxY) / 2;
  const scale = Math.min(
    (width - 2 * pad) / (bounds.maxX - bounds.minX),
    (height - 2 * pad) / (bounds.maxY - bounds.minY),
  );
  const cx = width / 2;
  const cy = height / 2;
  return {
    scale,
    x: (x: number) => cx + (x - midX) * scale,
    y: (y: number) => cy - (y - midY) * scale,
  };
}

/**
 * Backend metres (x east, y north, z up) to game coordinates (x east, y up,
 * z south).  One-to-one in metres: the 60 m backend field sits centred in
 * the 3D scene.
 */
export function missionToGame(x: number, y: number, z: number): [number, number, number] {
  return [x, z, -y];
}
