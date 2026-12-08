export interface Axes {
  x: number;
  y: number;
  z: number;
  spray: boolean;
}

/** Keyboard state plus the optional Web Serial joystick axes. */
export class InputState {
  private readonly down = new Set<string>();
  readonly axes: Axes = { x: 0, y: 0, z: 0, spray: false };

  constructor() {
    window.addEventListener("keydown", this.handleKeyDown);
    window.addEventListener("keyup", this.handleKeyUp);
  }

  private handleKeyDown = (event: KeyboardEvent): void => {
    if (event.target instanceof HTMLInputElement) return;
    this.down.add(event.key.toLowerCase());
  };

  private handleKeyUp = (event: KeyboardEvent): void => {
    this.down.delete(event.key.toLowerCase());
  };

  isDown(code: string): boolean {
    return this.down.has(code);
  }

  setAxes(axes: Axes): void {
    this.axes.x = axes.x;
    this.axes.y = axes.y;
    this.axes.z = axes.z;
    this.axes.spray = axes.spray;
  }

  clear(): void {
    this.down.clear();
    this.axes.x = 0;
    this.axes.y = 0;
    this.axes.z = 0;
    this.axes.spray = false;
  }

  dispose(): void {
    window.removeEventListener("keydown", this.handleKeyDown);
    window.removeEventListener("keyup", this.handleKeyUp);
    this.clear();
  }
}