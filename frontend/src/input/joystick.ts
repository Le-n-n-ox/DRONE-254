export interface JoystickAxes {
  x: number;
  y: number;
  z: number;
  spray: boolean;
}

export interface JoystickConnection {
  disconnect(): void;
}

const formatError = (error: unknown): string =>
  `Serial error: ${error instanceof Error ? error.message : String(error)} (use Chrome/Edge)`;

/** Opens the ESP32 joystick at 115200 baud and parses "x,y,btn" / "x,y,z,btn" lines. */
export async function connectJoystick(
  onAxes: (axes: JoystickAxes) => void,
  onConnected: () => void,
  onError: (message: string) => void,
): Promise<JoystickConnection> {
  if (!("serial" in navigator) || !navigator.serial) {
    throw new Error(formatError(new Error("Web Serial not supported")));
  }

  const port = await navigator.serial.requestPort();
  await port.open({ baudRate: 115200 });
  if (!port.readable) throw new Error(formatError(new Error("Serial port is not readable")));
  onConnected();

  const reader = port.readable.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  const readLoop = async (): Promise<void> => {
    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let index: number;
        while ((index = buffer.indexOf("\n")) >= 0) {
          const line = buffer.slice(0, index).trim();
          buffer = buffer.slice(index + 1);
          const values = line.split(",").map(Number);
          if (values.length < 3 || values.some(Number.isNaN)) continue;
          const normal = (value: number) =>
            Math.abs((value - 512) / 512) < 0.1 ? 0 : (value - 512) / 512;
          onAxes({
            x: normal(values[0] ?? 0),
            y: -normal(values[1] ?? 0),
            z: values.length > 3 ? -normal(values[2] ?? 0) : 0,
            spray: (values[values.length - 1] ?? 1) === 0,
          });
        }
      }
    } catch (error) {
      onError(formatError(error));
    }
  };
  void readLoop();

  return {
    disconnect(): void {
      void reader.cancel().catch(() => {
        /* the port may already be closed */
      });
      void port.close().catch(() => {
        /* ignore */
      });
    },
  };
}