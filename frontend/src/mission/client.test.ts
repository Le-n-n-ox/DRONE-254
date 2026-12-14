import { describe, expect, test } from "vitest";
import {
  applyAiDraft,
  connectionLost,
  formatOutcome,
  isFinalState,
  isTerminalState,
  parseTargets,
  voiceCueForOutcome,
  voiceKeyForControl,
  windFromTelemetry,
} from "./client";
import voiceLines from "../voice/voiceLines.json";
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

describe("voiceKeyForControl", () => {
  test("maps each control action to its line", () => {
    expect(voiceKeyForControl("pause")).toBe("mission_pause");
    expect(voiceKeyForControl("resume")).toBe("mission_resume");
    expect(voiceKeyForControl("stop")).toBe("mission_stop");
    expect(voiceKeyForControl("return-home")).toBe("mission_home");
  });
});

describe("voiceCueForOutcome", () => {
  test("completed announces with coverage", () => {
    expect(voiceCueForOutcome("completed", 97.4)).toEqual({
      key: "mission_done",
      vars: { cov: "97" },
    });
  });

  test("early safety ends announce with coverage", () => {
    expect(voiceCueForOutcome("returned_early", 61.2)).toEqual({
      key: "mission_early",
      vars: { cov: "61" },
    });
    expect(voiceCueForOutcome("aborted_by_safety", 0)).toEqual({
      key: "mission_early",
      vars: { cov: "0" },
    });
  });

  test("failures announce without coverage", () => {
    expect(voiceCueForOutcome("failed", 50)).toEqual({ key: "mission_fail" });
    expect(voiceCueForOutcome("incomplete", 80)).toEqual({ key: "mission_fail" });
  });

  test("missing coverage reads as zero", () => {
    expect(voiceCueForOutcome("completed", undefined)).toEqual({
      key: "mission_done",
      vars: { cov: "0" },
    });
  });
});

describe("mission voice lines exist", () => {
  test("every cue key resolves to a non-empty line", () => {
    const lines = voiceLines as Record<string, string[] | string>;
    const keys = [
      "mission_start",
      voiceKeyForControl("pause"),
      voiceKeyForControl("resume"),
      voiceKeyForControl("stop"),
      voiceKeyForControl("return-home"),
      voiceCueForOutcome("completed", 99).key,
      voiceCueForOutcome("returned_early", 50).key,
      voiceCueForOutcome("failed", 0).key,
    ];
    expect(new Set(keys).size).toBe(keys.length);
    for (const key of keys) {
      const entry = lines[key];
      const text = Array.isArray(entry) ? entry[0] : entry;
      expect(typeof text === "string" && (text as string).length > 0).toBe(true);
    }
  });
});

describe("applyAiDraft", () => {
  test("maps actions and rates onto the form", () => {
    expect(applyAiDraft({ action: "spray_full", rate_l_per_ha: 15 })).toEqual({
      mode: "full_coverage",
      rate_l_per_ha: 15,
      note: "AI draft applied: mode full_coverage, rate 15.",
    });
    expect(applyAiDraft({ action: "survey" })).toEqual({
      mode: "survey",
      rate_l_per_ha: null,
      note: "AI draft applied: mode survey.",
    });
  });

  test("unknown actions fill nothing", () => {
    expect(applyAiDraft({ action: "orbit_the_moon" })).toEqual({
      mode: null,
      rate_l_per_ha: null,
      note: "AI draft had nothing usable; the form is unchanged.",
    });
  });
});

describe("connectionLost", () => {
  test("shows after the first failed poll", () => {
    expect(connectionLost(0)).toBe(false);
    expect(connectionLost(1)).toBe(true);
    expect(connectionLost(5)).toBe(true);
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
