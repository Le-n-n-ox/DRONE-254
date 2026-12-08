export const ease = (k: number, dt: number): number => 1 - Math.exp(-k * dt);

/** Shortest angular distance from `from` to `to`, in [-PI, PI]. */
export function angleDelta(from: number, to: number): number {
  return Math.atan2(Math.sin(to - from), Math.cos(to - from));
}

/** Move `current` toward `to` with exponential easing; returns the new angle. */
export function approachAngle(current: number, to: number, dt: number, k = 3): number {
  return current + angleDelta(current, to) * ease(k, dt);
}

/** The drone's yaw convention: it faces -x when yaw is 0. */
export function yawTo(dx: number, dz: number): number {
  return Math.atan2(-dx, -dz);
}

export function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}