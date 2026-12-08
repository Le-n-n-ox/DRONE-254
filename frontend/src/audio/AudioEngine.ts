import { API_BASE, type Status } from "../api";

const LOOP_SFX = ["hum", "spray", "tractor"] as const;
const ONE_SHOT_FREQS: Record<string, number> = {
  ping: 1320,
  chime: 880,
  mode: 600,
};

export interface AudioDeps {
  onElevenStatus: (eleven: boolean) => void;
  onLog: (message: string) => void;
}

interface LoopClip {
  source: AudioBufferSourceNode;
  gain: GainNode;
}

interface SynthLayers {
  oscillators: OscillatorNode[];
  baseFrequencies: number[];
  lowpass: BiquadFilterNode;
  humGain: GainNode;
  sprayGain: GainNode;
  tractorGain: GainNode;
}

/**
 * Web Audio soundtrack: the original synth layers plus the ElevenLabs loops/one-shots.
 * Starts on the first pointer/key gesture, exactly like the original.
 */
export class AudioEngine {
  private context: AudioContext | null = null;
  private master: GainNode | null = null;
  private voiceGain: GainNode | null = null;
  private synth: SynthLayers | null = null;
  private readonly buffers = new Map<string, AudioBuffer>();
  private readonly loops = new Map<string, LoopClip>();
  private readonly lastShot: Record<string, number> = {};
  private readonly voiceSources = new Set<AudioBufferSourceNode>();
  private muted = false;
  private eleven = false;
  private initialized = false;

  constructor(private readonly deps: AudioDeps) {}

  get isReady(): boolean {
    return this.context !== null;
  }

  get isMuted(): boolean {
    return this.muted;
  }

  get isElevenLabs(): boolean {
    return this.eleven;
  }

  requireContext(): AudioContext {
    const context = this.context;
    if (!context) throw new Error("audio not initialized");
    return context;
  }

  getVoiceGain(): GainNode | null {
    return this.voiceGain;
  }

  async init(): Promise<void> {
    if (this.initialized) return;
    this.initialized = true;
    const AudioContextCtor =
      window.AudioContext ??
      (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    const context = new AudioContextCtor();
    this.context = context;

    const master = context.createGain();
    master.gain.value = 0.5;
    master.connect(context.destination);
    this.master = master;

    const voiceGain = context.createGain();
    voiceGain.gain.value = 1.4;
    voiceGain.connect(context.destination);
    this.voiceGain = voiceGain;

    const lowpass = context.createBiquadFilter();
    lowpass.type = "lowpass";
    lowpass.frequency.value = 1400;
    const humGain = context.createGain();
    humGain.gain.value = 0;
    lowpass.connect(humGain);
    humGain.connect(master);

    const frequencies = [170, 173.5, 340];
    const oscillators = frequencies.map((frequency) => {
      const oscillator = context.createOscillator();
      oscillator.type = "sawtooth";
      oscillator.frequency.value = frequency;
      oscillator.connect(lowpass);
      oscillator.start();
      return oscillator;
    });

    const noiseBuffer = context.createBuffer(1, context.sampleRate * 2, context.sampleRate);
    const noiseData = noiseBuffer.getChannelData(0);
    for (let i = 0; i < noiseData.length; i++) noiseData[i] = Math.random() * 2 - 1;
    const noise = context.createBufferSource();
    noise.buffer = noiseBuffer;
    noise.loop = true;
    const highpass = context.createBiquadFilter();
    highpass.type = "highpass";
    highpass.frequency.value = 2500;
    const sprayGain = context.createGain();
    sprayGain.gain.value = 0;
    noise.connect(highpass);
    highpass.connect(sprayGain);
    sprayGain.connect(master);
    noise.start();

    const tractorOsc = context.createOscillator();
    tractorOsc.type = "sawtooth";
    tractorOsc.frequency.value = 42;
    const tractorFilter = context.createBiquadFilter();
    tractorFilter.type = "lowpass";
    tractorFilter.frequency.value = 280;
    const amp = context.createGain();
    amp.gain.value = 0.5;
    const lfo = context.createOscillator();
    lfo.frequency.value = 11;
    const lfoGain = context.createGain();
    lfoGain.gain.value = 0.4;
    lfo.connect(lfoGain);
    lfoGain.connect(amp.gain);
    lfo.start();
    const tractorGain = context.createGain();
    tractorGain.gain.value = 0;
    tractorOsc.connect(tractorFilter);
    tractorFilter.connect(amp);
    amp.connect(tractorGain);
    tractorGain.connect(master);
    tractorOsc.start();

    this.synth = { oscillators, baseFrequencies: frequencies, lowpass, humGain, sprayGain, tractorGain };

    try {
      const response = await fetch(API_BASE + "/api/status");
      const data = (await response.json()) as Status;
      this.eleven = data.eleven;
      this.deps.onElevenStatus(data.eleven);
      if (!data.eleven) {
        this.deps.onLog("No ElevenLabs key found by server - using browser voice");
      }
    } catch {
      this.deps.onLog("Tip: run start.bat for the ElevenLabs Kiswahili voice + sounds");
    } finally {
      if (this.eleven) void this.loadSfx();
    }
  }

  setMuted(muted: boolean): void {
    this.muted = muted;
  }

  toggleMute(): boolean {
    this.muted = !this.muted;
    return this.muted;
  }

  private async loadSfx(): Promise<void> {
    const context = this.requireContext();
    for (const name of ["hum", "spray", "ping", "chime", "mode", "tractor"]) {
      try {
        const response = await fetch(`${API_BASE}/api/sfx?name=${name}`);
        if (!response.ok) throw new Error(await response.text());
        const buffer = await context.decodeAudioData(await response.arrayBuffer());
        this.buffers.set(name, buffer);
        if ((LOOP_SFX as readonly string[]).includes(name)) {
          const source = context.createBufferSource();
          source.buffer = buffer;
          source.loop = true;
          const gain = context.createGain();
          gain.gain.value = 0;
          source.connect(gain);
          gain.connect(this.master!);
          source.start();
          this.loops.set(name, { source, gain });
        }
      } catch (error) {
        this.deps.onLog(`SFX ${name} failed: ${String(error).slice(0, 80)}`);
      }
    }
  }

  playBuffer(buffer: AudioBuffer): Promise<void> {
    const context = this.requireContext();
    return new Promise((resolve) => {
      const source = context.createBufferSource();
      source.buffer = buffer;
      source.connect(this.voiceGain!);
      source.onended = () => {
        this.voiceSources.delete(source);
        resolve();
      };
      this.voiceSources.add(source);
      source.start();
    });
  }

  stopVoice(): void {
    for (const source of this.voiceSources) {
      try {
        source.stop();
      } catch {
        /* already stopped */
      }
    }
    this.voiceSources.clear();
  }

  async fetchTts(text: string): Promise<ArrayBuffer> {
    const response = await fetch(`${API_BASE}/api/tts?text=${encodeURIComponent(text)}`);
    if (!response.ok) throw new Error((await response.text()) || `HTTP ${response.status}`);
    return response.arrayBuffer();
  }

  oneShot(name: string, volume = 0.6): void {
    if (!this.context || this.muted) return;
    const context = this.context;
    const now = context.currentTime;
    if ((this.lastShot[name] ?? 0) > now - 0.25) return;
    this.lastShot[name] = now;

    const gain = context.createGain();
    gain.gain.value = volume;
    gain.connect(this.master!);

    const buffer = this.buffers.get(name);
    if (buffer) {
      const source = context.createBufferSource();
      source.buffer = buffer;
      source.connect(gain);
      source.start();
      return;
    }

    const oscillator = context.createOscillator();
    oscillator.type = "sine";
    oscillator.frequency.value = ONE_SHOT_FREQS[name] ?? 700;
    if (name === "chime") oscillator.frequency.setValueAtTime(1320, now + 0.1);
    gain.gain.setValueAtTime(volume * 0.4, now);
    gain.gain.exponentialRampToValueAtTime(0.001, now + 0.25);
    oscillator.connect(gain);
    oscillator.start(now);
    oscillator.stop(now + 0.3);
  }

  tick(speed: number, spraying: boolean, droneCount: number, talking: boolean, tractorLevel: number): void {
    const synth = this.synth;
    const context = this.context;
    if (!synth || !context || !this.master) return;

    const now = context.currentTime;
    const masterScale = (this.muted ? 0 : 1) * (talking ? 0.45 : 1);
    const hum = Math.min(0.4, 0.12 + 0.04 * Math.log2(droneCount + 1));
    const sprayLevel = spraying ? 0.25 : 0;

    synth.oscillators.forEach((oscillator, index) => {
      const base = synth.baseFrequencies[index] ?? 170;
      oscillator.frequency.setTargetAtTime(base * (1 + speed / 45), now, 0.1);
    });

    const humLoop = this.loops.get("hum");
    const sprayLoop = this.loops.get("spray");
    const tractorLoop = this.loops.get("tractor");

    synth.humGain.gain.setTargetAtTime(humLoop ? 0 : masterScale * hum, now, 0.1);
    synth.sprayGain.gain.setTargetAtTime(sprayLoop ? 0 : masterScale * sprayLevel, now, 0.05);
    synth.tractorGain.gain.setTargetAtTime(tractorLoop ? 0 : masterScale * tractorLevel, now, 0.2);

    if (humLoop) {
      humLoop.gain.gain.setTargetAtTime(masterScale * hum * 2.6, now, 0.1);
      humLoop.source.playbackRate.setTargetAtTime(1 + speed / 70, now, 0.1);
    }
    if (sprayLoop) {
      sprayLoop.gain.gain.setTargetAtTime(masterScale * sprayLevel * 3, now, 0.05);
    }
    if (tractorLoop) {
      tractorLoop.gain.gain.setTargetAtTime(masterScale * tractorLevel * 2.5, now, 0.2);
    }
  }
}