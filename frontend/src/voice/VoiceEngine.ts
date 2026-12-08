export interface VoiceDeps {
  /** The audio context exists and the game can play audio. */
  ready(): boolean;
  /** The voice toggle is on. */
  enabled(): boolean;
  /** ElevenLabs is configured on the server. */
  isEleven(): boolean;
  /** Play one line through ElevenLabs (or throw). */
  speak(text: string): Promise<void>;
  /** Browser speechSynthesis fallback. */
  browserSpeak(text: string): Promise<void>;
  onSubtitle(text: string, visible: boolean): void;
  onLog(message: string): void;
  now(): number;
}

export interface VoiceOptions {
  p?: number;
  cd?: number;
  vars?: Record<string, string>;
}

interface QueueItem {
  text: string;
  priority: number;
  timestamp: number;
}

const stripTags = (text: string): string => text.replace(/\[[^\]]*\]\s*/g, "");

/**
 * The voice queue: cooldowns, priority (max 3), no immediate repeat, and the
 * stale-line drop (25 s for p>=3, else 9 s). Port of the original SW/say/pump.
 */
export class VoiceEngine {
  private readonly queue: QueueItem[] = [];
  private busy = false;
  private readonly cooldown: Record<string, number> = {};
  private readonly lastIndex: Record<string, number> = {};
  private quiet = 0;
  private warned = false;
  private readonly lines: Record<string, string[]>;

  constructor(
    lines: Record<string, string[]>,
    private readonly deps: VoiceDeps,
  ) {
    this.lines = lines;
  }

  get isBusy(): boolean {
    return this.busy;
  }

  get queueLength(): number {
    return this.queue.length;
  }

  say(key: string, options: VoiceOptions = {}): void {
    if (!this.deps.ready() || !this.deps.enabled()) return;
    const lines = this.lines[key];
    if (!lines) return;

    const now = this.deps.now();
    if ((this.cooldown[key] ?? 0) > now) return;
    this.cooldown[key] = now + (options.cd ?? 6);

    let index = Math.floor(Math.random() * lines.length);
    if (lines.length > 1 && index === (this.lastIndex[key] ?? -1)) {
      index = (index + 1) % lines.length;
    }
    this.lastIndex[key] = index;

    const template = lines[index] ?? "";
    const text = template.replace(/\{(\w+)\}/g, (_match, name: string) => options.vars?.[name] ?? "");

    this.queue.push({ text, priority: options.p ?? 1, timestamp: now });
    this.queue.sort((a, b) => b.priority - a.priority);
    if (this.queue.length > 3) this.queue.length = 3;
    void this.pump();
  }

  /** Advance the idle timer; call once per frame. */
  tick(dt: number): void {
    if (!this.deps.ready()) return;
    this.quiet += dt;
    if (this.quiet > 25 && !this.busy && this.queue.length === 0) {
      this.quiet = 0;
      this.say("idle", { cd: 0, p: 0 });
    }
  }

  stop(): void {
    this.queue.length = 0;
    this.busy = false;
  }

  private async pump(): Promise<void> {
    if (this.busy || this.queue.length === 0) return;
    const item = this.queue.shift();
    if (!item) return;

    if (this.deps.now() - item.timestamp > (item.priority >= 3 ? 25 : 9)) {
      this.quiet = 0;
      void this.pump();
      return;
    }

    this.busy = true;
    try {
      if (!this.deps.isEleven()) throw "nokey";
      this.deps.onSubtitle(stripTags(item.text), true);
      await this.deps.speak(item.text);
      if (!this.deps.enabled()) throw "off";
    } catch (error) {
      if (error !== "off" && error !== "nokey" && !this.warned) {
        this.warned = true;
        this.deps.onLog(`Voice error: ${String(error)} (using browser voice)`);
      }
      this.deps.onSubtitle(stripTags(item.text), true);
      if (this.deps.enabled()) {
        try {
          await this.deps.browserSpeak(stripTags(item.text));
        } catch {
          /* the browser fallback is best-effort */
        }
      }
    }

    this.busy = false;
    this.quiet = 0;
    this.deps.onSubtitle("", false);
    setTimeout(() => void this.pump(), 350);
  }
}