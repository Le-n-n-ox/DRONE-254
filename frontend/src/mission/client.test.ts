import { describe, expect, test } from "vitest";
import {
  formatOutcome,
  isFinalState,
  isTerminalState,
  parseTargets,
  windFromTelemetry,
} from "./client";
import type { Telemetry } from "./types";

describe("parseTargets", () => {
  test("parses x,y pairs, one per line", () => {
    expect(parseTargets("-20,-20\n20,-20")).toEqual([
      [-20, -20],
      [20, -20],
    ]);
  });

  test("accepts spaces and mixed separators", () => {
    expect(parseTargets("10 20\n30, 40")).toEqual([
      [10, 20],
      [30, 40],
    ]);
    expect(parseTargets("1 2; 3 4")).toEqual([
      [1, 2],
      [3, 4],
    ]);
  });

  test("skips junk lines and keeps the good pairs", () => {
    expect(parseTargets("hello\n10 20\n5\n30,40,50")).toEqual([
      [10, 20],
      [30, 40],
    ]);
  });

  test("empty input gives no targets", () => {
    expect(parseTargets("")).toEqual([]);
    expect(parseTargets("   \n  ")).toEqual([]);
  });
});

describe("isTerminalState", () => {
  test.each(["DONE", "FAILED", "ABORT_RTL", "EMERGENCY_LAND", "LANDING"])(
    "%s is terminal",
    (state) => {
      expect(isTerminalState(state)).toBe(true);
    },
  );

  test.each(["TAKEOFF", "TRANSIT", "SPRAYING", "PAUSED", "RETURN_HOME", undefined])(
    "%s is not terminal",
    (state) => {
      expect(isTerminalState(state)).toBe(false);
    },
  );
});

describe("isFinalState", () => {
  test("only DONE and FAILED are final", () => {
    expect(isFinalState("DONE")).toBe(true);
    expect(isFinalState("FAILED")).toBe(true);
    expect(isFinalState("EMERGENCY_LAND")).toBe(false);
    expect(isFinalState("ABORT_RTL")).toBe(false);
    expect(isFinalState("LANDING")).toBe(false);
    expect(isFinalState("SPRAYING")).toBe(false);
    expect(isFinalState(undefined)).toBe(false);
  });
});

describe("formatOutcome", () => {
  test("humanises snake_case outcomes", () => {
    expect(formatOutcome("stopped_by_operator")).toBe("Stopped by operator");
    expect(formatOutcome("completed")).toBe("Completed");
    expect(formatOutcome("returned_early")).toBe("Returned early");
  });

  test("missing outcome is not finished", () => {
    expect(formatOutcome(undefined)).toBe("Not finished");
    expect(formatOutcome("")).toBe("Not finished");
  });
});

describe("windFromTelemetry", () => {
  const base: Telemetry = { x: 0, y: 0, z: 0, battery_pct: 100 };

  test("reads the wind speed from extras", () => {
    expect(windFromTelemetry({ ...base, extra: { wind_speed_mps: 4.5 } })).toBe(4.5);
  });

  test("missing or bad wind reads as null", () => {
    expect(windFromTelemetry(null)).toBeNull();
    expect(windFromTelemetry(undefined)).toBeNull();
    expect(windFromTelemetry(base)).toBeNull();
    expect(windFromTelemetry({ ...base, extra: {} })).toBeNull();
    expect(windFromTelemetry({ ...base, extra: { wind_speed_mps: "fast" } })).toBeNull();
    expect(
      windFromTelemetry({ ...base, extra: { wind_speed_mps: Number.NaN } }),
    ).toBeNull();
  });
});
