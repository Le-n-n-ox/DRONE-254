import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { VoiceEngine, type VoiceDeps } from "./VoiceEngine";

const LINES: Record<string, string[]> = {
  greet: ["one", "two"],
  k0: ["zero"],
  k1: ["one"],
  k2: ["two"],
  k3: ["three"],
  k4: ["four"],
  k5: ["five"],
  k6: ["six"],
  k7: ["seven"],
  k8: ["eight"],
  k9: ["nine"],
};

function setup() {
  let now = 0;
  const spoken: string[] = [];
  let gated = false;
  let releaseFirst: (() => void) | null = null;

  const deps: VoiceDeps = {
    ready: () => true,
    enabled: () => true,
    isEleven: () => true,
    speak: async (text) => {
      spoken.push(text);
      if (gated) {
        gated = false;
        await new Promise<void>((resolve) => {
          releaseFirst = resolve;
        });
      }
    },
    browserSpeak: async () => {},
    onSubtitle: () => {},
    onLog: () => {},
    now: () => now,
  };

  return {
    deps,
    voice: new VoiceEngine(LINES, deps),
    spoken,
    advance(seconds: number): void {
      now = seconds;
    },
    blockFirst(): void {
      gated = true;
    },
    releaseFirst(): void {
      releaseFirst?.();
    },
  };
}

const flush = async (): Promise<void> => {
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
};

describe("VoiceEngine say()", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("cooldowns the same line for the default 6 seconds", async () => {
    const v = setup();
    v.voice.say("greet");
    v.voice.say("greet");
    await flush();
    expect(v.spoken).toHaveLength(1);
    expect(["one", "two"]).toContain(v.spoken[0]);
  });

  it("does not repeat the same line twice in a row", async () => {
    const v = setup();
    vi.spyOn(Math, "random").mockReturnValue(0);
    v.voice.say("greet", { cd: 0 });
    v.advance(1);
    v.voice.say("greet", { cd: 0 });
    await vi.advanceTimersByTimeAsync(1000);
    expect(v.spoken).toEqual(["one", "two"]);
  });

  it("caps the queue at three and keeps higher priority ahead", async () => {
    const v = setup();
    v.blockFirst();
    for (let i = 0; i < 10; i++) {
      v.voice.say(`k${i}`, { p: i >= 8 ? 3 : 1, cd: 0 });
    }
    expect(v.voice.queueLength).toBe(3);
    v.releaseFirst();
    await vi.advanceTimersByTimeAsync(1000);
    expect(v.spoken[1]).toBe("eight");
    expect(v.spoken[2]).toBe("nine");
  });

  it("renders {var} substitutions from the options", async () => {
    const v = setup();
    const seen: string[] = [];
    const engine = new VoiceEngine({ tpl: ["a {x} b {y}"] }, {
      ...v.deps,
      speak: async (text) => {
        seen.push(text);
      },
    });
    engine.say("tpl", { vars: { x: "one", y: "two" } });
    await flush();
    expect(seen).toEqual(["a one b two"]);
  });
});