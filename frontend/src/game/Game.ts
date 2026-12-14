import * as THREE from "three";
import { AudioEngine } from "../audio/AudioEngine";
import { InputState } from "../input/InputState";
import { connectJoystick, type JoystickConnection } from "../input/joystick";
import { VoiceEngine, type VoiceOptions } from "../voice/VoiceEngine";
import { swNum } from "../voice/swNum";
import rawLines from "../voice/voiceLines.json";
import type { CompareStats, GameMode, HudState } from "../types";
import { Field, type Plant, type PlantKind } from "./field";
import { cloneDrone, createDrone, enableDroneShadows, type DroneRig } from "./drone";
import { SprayParticles } from "./particles";
import { Tractor } from "./tractor";
import { ease, angleDelta, clamp, yawTo } from "./physics";

const LINES: Record<string, string[]> = (() => {
  const result: Record<string, string[]> = {};
  for (const [key, value] of Object.entries(rawLines)) {
    result[key] = Array.isArray(value) ? value : [value];
  }
  return result;
})();

const MODES: GameMode[] = ["MANUAL", "AUTO", "AUTOMATION"];

const NEXT_MODE: Record<GameMode, GameMode> = {
  MANUAL: "AUTO",
  AUTO: "AUTOMATION",
  AUTOMATION: "MANUAL",
  COMPARE: "COMPARE",
};

interface Helper {
  rig: DroneRig;
  velocity: THREE.Vector3;
  desired: THREE.Vector3;
  yaw: number;
  waypoints: THREE.Vector3[];
  wi: number;
  target: Plant | null;
  sprayTime: number;
}

/** Live mission pose in game coordinates (mapped by the mission panel). */
export interface LivePose {
  x: number;
  y: number;
  z: number;
  pump: boolean;
}

export interface GameApi {
  setMode(mode: GameMode): void;
  setDroneCount(count: number): void;
  toggleSound(): void;
  toggleVoice(): void;
  connectJoystick(): Promise<void>;
  say(key: string, options?: VoiceOptions): void;
  log(message: string): void;
  /** Show the live mission drone at a pose, or hide it with null. */
  setLivePose(pose: LivePose | null): void;
  clearLiveTrail(): void;
  /** Draw the mission field boundary loop (game x/z points), or remove it. */
  setLiveField(boundary: Array<[number, number]> | null): void;
  /** Route the joystick button to a mission action (PAUSE) instead of spray. */
  setJoystickButtonAction(action: (() => void) | null): void;
  cycleQuality(): void;
  dispose(): void;
}

export interface GameCallbacks {
  onHud: (hud: HudState) => void;
  onSubtitle?: (text: string, visible: boolean) => void;
}

export class Game implements GameApi {
  private readonly scene = new THREE.Scene();
  private readonly camera: THREE.PerspectiveCamera;
  private readonly compareCamera: THREE.PerspectiveCamera;
  private readonly renderer: THREE.WebGLRenderer;
  private readonly clock = new THREE.Clock();
  /** Test-only: ?fast=1 raises the per-frame delta cap so headless software WebGL can finish a scan. */
  private readonly fast = /[?&]fast=1(?:&|$)/.test(window.location.search);
  private readonly field: Field;
  private readonly spray: SprayParticles;
  private readonly tractor: Tractor;
  private readonly main: DroneRig;
  private readonly live: DroneRig;
  private readonly liveTrail: THREE.InstancedMesh;
  private liveTrailNext = 0;
  private liveTrailCount = 0;
  private liveLast: THREE.Vector3 | null = null;
  private liveFieldLoop: THREE.LineLoop | null = null;
  private joystickAction: (() => void) | null = null;
  private wasButton = false;
  private quality: "high" | "low" = "low";
  private qualityAuto = true;
  private fpsEma = 60;
  private fpsFrames = 0;
  private readonly input = new InputState();
  private readonly audio: AudioEngine;
  private readonly voice: VoiceEngine;
  private readonly velocity = new THREE.Vector3();
  private readonly desired = new THREE.Vector3();
  private readonly cameraTarget = new THREE.Vector3();
  private readonly targetPosition = new THREE.Vector3();
  private readonly helpers: Helper[] = [];
  private readonly logLines: string[] = [];
  private readonly voiceBuffers = new Map<string, Promise<AudioBuffer>>();
  private readonly foundTimes: number[] = [];

  private mode: GameMode = "MANUAL";
  private yaw = 0;
  private yawVelocity = 0;
  private waypoints: THREE.Vector3[] = [];
  private waypointIndex = 0;
  private target: Plant | null = null;
  private sprayTime = 0;
  private wasSpray = false;
  private hoverTime = 0;
  private allDone = false;
  private droneCount = 1;
  private joystickConnected = false;
  private voiceOn = true;
  private joystick: JoystickConnection | null = null;
  private audioReady = false;
  private running = false;
  private frameId = 0;
  private hudTimer = 0;
  private voiceLines: Record<string, string[]> = LINES;

  constructor(
    private readonly host: HTMLElement,
    private readonly callbacks: GameCallbacks,
  ) {
    this.scene.background = new THREE.Color(0x87ceeb);
    this.scene.fog = new THREE.Fog(0x87ceeb, 80, 250);

    this.camera = new THREE.PerspectiveCamera(60, 1, 0.1, 1000);
    this.camera.position.set(0, 6, 12);
    this.compareCamera = new THREE.PerspectiveCamera(60, 1, 0.1, 1000);

    this.renderer = new THREE.WebGLRenderer({ antialias: true });
    this.renderer.setSize(window.innerWidth, window.innerHeight);
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    this.host.appendChild(this.renderer.domElement);

    const hemi = new THREE.HemisphereLight(0xffffff, 0x446622, 0.9);
    this.scene.add(hemi);
    const sun = new THREE.DirectionalLight(0xfff2cc, 1.2);
    sun.position.set(45, 38, 25);
    sun.castShadow = true;
    sun.shadow.mapSize.set(1024, 1024);
    sun.shadow.camera.left = -70;
    sun.shadow.camera.right = 70;
    sun.shadow.camera.top = 70;
    sun.shadow.camera.bottom = -70;
    sun.shadow.camera.near = 1;
    sun.shadow.camera.far = 200;
    sun.shadow.bias = -0.0005;
    this.scene.add(sun);

    this.field = new Field(this.scene);
    this.spray = new SprayParticles(this.scene);
    this.tractor = new Tractor({
      scene: this.scene,
      plants: this.field.tractorPlants,
      mainPlants: this.field.plants,
      camera: this.compareCamera,
      squashedMaterial: this.field.materials.squashed,
    });

    this.main = createDrone();
    this.main.group.position.set(-55, 8, -55);
    enableDroneShadows(this.main);
    this.scene.add(this.main.group);
    this.tractor.group.traverse((child) => {
      if ((child as THREE.Mesh).isMesh === true) (child as THREE.Mesh).castShadow = true;
    });

    // ?quality=high|low pins the quality (screenshots, slow machines); else auto.
    const pinned = /[?&]quality=(high|low)(?:&|$)/.exec(window.location.search)?.[1];
    if (pinned === "high" || pinned === "low") {
      this.quality = pinned;
      this.qualityAuto = false;
    }
    this.applyQuality();

    // Live mission drone: reuses the drone model, hidden until telemetry arrives.
    this.live = cloneDrone(this.main);
    this.live.group.visible = false;
    this.live.beam.visible = false;
    this.scene.add(this.live.group);
    const trailGeometry = new THREE.CircleGeometry(1.4, 12);
    trailGeometry.rotateX(-Math.PI / 2);
    this.liveTrail = new THREE.InstancedMesh(
      trailGeometry,
      new THREE.MeshBasicMaterial({
        color: 0x39d353,
        transparent: true,
        opacity: 0.55,
        depthWrite: false,
      }),
      400,
    );
    this.liveTrail.count = 0;
    this.liveTrail.frustumCulled = false;
    this.scene.add(this.liveTrail);

    this.audio = new AudioEngine({
      onElevenStatus: () => this.pushHud(),
      onLog: (message) => this.addLog(message),
    });

    this.voice = new VoiceEngine(this.voiceLines, {
      ready: () => this.audio.isReady,
      enabled: () => this.voiceOn,
      isEleven: () => this.audio.isElevenLabs,
      speak: (text) => this.speakVoice(text),
      browserSpeak: (text) => browserSpeak(text),
      onSubtitle: (text, visible) => this.callbacks.onSubtitle?.(text, visible),
      onLog: (message) => this.addLog(message),
      now: () => performance.now() / 1000,
    });

    window.addEventListener("resize", this.handleResize);
    window.addEventListener("pointerdown", this.ensureAudio);
    window.addEventListener("keydown", this.ensureAudio);
    window.addEventListener("keydown", this.handleKeyDown);

    this.applyMode("MANUAL", true);
    this.pushHud();
    this.running = true;
    this.frameId = requestAnimationFrame(this.frame);
  }

  // ---------------------------------------------------------------- public API

  setMode(mode: GameMode): void {
    this.applyMode(mode, false);
  }

  setDroneCount(count: number): void {
    this.applyDroneCount(count);
  }

  toggleSound(): void {
    this.audio.setMuted(!this.audio.isMuted);
    this.pushHud();
  }

  toggleVoice(): void {
    this.voiceOn = !this.voiceOn;
    if (!this.voiceOn) {
      this.voice.stop();
      this.audio.stopVoice();
      cancelSpeechSynthesis();
    } else {
      this.voice.say("greet", { p: 3, cd: 0 });
    }
    this.pushHud();
  }

  async connectJoystick(): Promise<void> {
    try {
      this.joystick = await connectJoystick(
        (axes) => this.input.setAxes(axes),
        () => {
          this.joystickConnected = true;
          this.addLog("Joystick connected");
          this.voice.say("joy", { p: 2 });
          this.pushHud();
        },
        (message) => {
          this.addLog(message);
          this.voice.say("joyErr", { p: 2 });
        },
      );
      this.joystickConnected = true;
      this.pushHud();
    } catch (error) {
      this.addLog(error instanceof Error ? error.message : String(error));
      this.voice.say("joyErr", { p: 2 });
    }
  }

  say(key: string, options?: VoiceOptions): void {
    this.voice.say(key, options);
  }

  log(message: string): void {
    this.addLog(message);
  }

  setLivePose(pose: LivePose | null): void {
    if (!pose) {
      this.live.group.visible = false;
      this.liveLast = null;
      return;
    }
    const position = new THREE.Vector3(pose.x, pose.y, pose.z);
    this.live.group.visible = true;
    this.live.group.position.copy(position);
    this.live.spray.visible = pose.pump;
    this.live.beam.visible = pose.pump;
    if (pose.pump) {
      // Stamp green discs from the last pose so 2 s poll gaps stay continuous.
      const from = this.liveLast ?? position;
      const distance = from.distanceTo(position);
      const steps = Math.max(1, Math.floor(distance / 1.5));
      const matrix = new THREE.Matrix4();
      for (let step = 1; step <= steps; step++) {
        const point = from.clone().lerp(position, step / steps);
        matrix.makeTranslation(point.x, 0.06, point.z);
        this.liveTrail.setMatrixAt(this.liveTrailNext, matrix);
        this.liveTrailNext = (this.liveTrailNext + 1) % 400;
        this.liveTrailCount = Math.min(this.liveTrailCount + 1, 400);
      }
      this.liveTrail.count = this.liveTrailCount;
      this.liveTrail.instanceMatrix.needsUpdate = true;
      this.liveLast = position.clone();
    } else {
      this.liveLast = null;
    }
  }

  clearLiveTrail(): void {
    this.liveTrailNext = 0;
    this.liveTrailCount = 0;
    this.liveTrail.count = 0;
    this.liveLast = null;
  }

  setLiveField(boundary: Array<[number, number]> | null): void {
    if (this.liveFieldLoop) {
      this.scene.remove(this.liveFieldLoop);
      this.liveFieldLoop.geometry.dispose();
      this.liveFieldLoop = null;
    }
    if (!boundary || boundary.length < 3) return;
    const points = boundary.map(([x, z]) => new THREE.Vector3(x, 0.15, z));
    this.liveFieldLoop = new THREE.LineLoop(
      new THREE.BufferGeometry().setFromPoints(points),
      new THREE.LineBasicMaterial({ color: 0xffb300 }),
    );
    this.scene.add(this.liveFieldLoop);
  }

  setJoystickButtonAction(action: (() => void) | null): void {
    this.joystickAction = action;
  }

  cycleQuality(): void {
    this.quality = this.quality === "high" ? "low" : "high";
    this.qualityAuto = false;
    this.applyQuality();
    this.addLog(`Quality: ${this.quality.toUpperCase()}`);
    this.pushHud();
  }

  private applyQuality(): void {
    // High adds the 3,300 plant shadows and full pixel ratio; the drone,
    // tractor, fence and pad always cast.
    const high = this.quality === "high";
    for (const plant of this.field.plants) plant.mesh.castShadow = high;
    this.renderer.setPixelRatio(high ? Math.min(window.devicePixelRatio, 2) : 1);
  }

  private autoQuality(dt: number): void {
    if (!this.qualityAuto || dt <= 0) return;
    this.fpsEma += (1 / dt - this.fpsEma) * 0.05;
    this.fpsFrames += 1;
    if (this.fpsFrames < 120) return;
    this.fpsFrames = 0;
    if (this.quality === "low" && this.fpsEma > 25) {
      this.quality = "high";
      this.applyQuality();
      this.addLog("Quality: HIGH (auto)");
      this.pushHud();
    } else if (this.quality === "high" && this.fpsEma < 10) {
      this.quality = "low";
      this.applyQuality();
      this.addLog("Quality: LOW (auto)");
      this.pushHud();
    }
  }

  private addLog(message: string): void {
    this.logLines.unshift(message);
    if (this.logLines.length > 300) this.logLines.length = 300;
  }

  dispose(): void {
    this.running = false;
    cancelAnimationFrame(this.frameId);
    this.input.dispose();
    this.joystick?.disconnect();
    window.removeEventListener("resize", this.handleResize);
    window.removeEventListener("pointerdown", this.ensureAudio);
    window.removeEventListener("keydown", this.ensureAudio);
    window.removeEventListener("keydown", this.handleKeyDown);
    this.renderer.dispose();
    this.host.removeChild(this.renderer.domElement);
  }

  // ---------------------------------------------------------------- lifecycle

  private readonly frame = (): void => {
    if (!this.running) return;
    this.frameId = requestAnimationFrame(this.frame);
    const rawDt = this.clock.getDelta();
    this.update(Math.min(rawDt, this.fast ? 0.5 : 0.05), rawDt);
  };

  private readonly handleResize = (): void => {
    this.camera.aspect = window.innerWidth / window.innerHeight;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(window.innerWidth, window.innerHeight);
  };

  private readonly ensureAudio = (): void => {
    if (this.audioReady) return;
    this.audioReady = true;
    void this.audio.init().then(() => {
      this.voice.say("greet", { p: 3 });
      this.pushHud();
    });
  };

  private readonly handleKeyDown = (event: KeyboardEvent): void => {
    if (event.target instanceof HTMLInputElement) return;
    if (event.key.toLowerCase() === "m") {
      this.applyMode(NEXT_MODE[this.mode], false);
    }
  };

  // ---------------------------------------------------------------- loop

  private update(dt: number, rawDt?: number): void {
    this.autoQuality(rawDt ?? dt);
    for (const prop of this.main.props) prop.rotation.y += 1;
    if (this.live.group.visible) {
      for (const prop of this.live.props) prop.rotation.y += 1;
    }
    const button = this.input.axes.spray;
    if (button && !this.wasButton && this.joystickAction) this.joystickAction();
    this.wasButton = button;

    let spraying = false;
    this.desired.set(0, 0, 0);

    if (this.mode === "MANUAL") {
      const forward =
        (this.input.isDown("w") ? 1 : 0) -
        (this.input.isDown("s") ? 1 : 0) +
        this.input.axes.y;
      const strafe =
        (this.input.isDown("d") ? 1 : 0) -
        (this.input.isDown("a") ? 1 : 0) +
        this.input.axes.x;
      const vertical =
        (this.input.isDown("e") ? 1 : 0) -
        (this.input.isDown("q") ? 1 : 0) +
        this.input.axes.z;

      this.yawVelocity +=
        ((this.input.isDown("arrowleft") ? 1 : 0) -
          (this.input.isDown("arrowright") ? 1 : 0)) *
          2 -
          this.yawVelocity;
      this.yawVelocity *= ease(4, dt);
      this.yaw += this.yawVelocity * dt;

      this.desired.set(
        (-Math.sin(this.yaw) * forward + Math.cos(this.yaw) * strafe) * 30,
        vertical * 12,
        (-Math.cos(this.yaw) * forward - Math.sin(this.yaw) * strafe) * 30,
      );

      if (this.input.isDown(" ") || (this.input.axes.spray && !this.joystickAction)) {
        spraying = true;
        if (!this.wasSpray) this.voice.say("spray", { cd: 12 });
        this.field.treat(
          this.main.group.position,
          1.8,
          () => this.onTreated(),
          () => this.addLog("Manually treated plant"),
        );
      }
    } else {
      if (
        (this.mode === "AUTOMATION" || this.mode === "COMPARE") &&
        !this.target
      ) {
        this.target = this.field.findUntreated() ?? null;
      }
      if (this.target) {
        this.targetPosition.copy(this.target.mesh.position).setY(3);
        if (this.goTo(this.targetPosition, dt) < 0.8) {
          spraying = true;
          this.sprayTime += dt;
          if (this.sprayTime > 0.8) {
            this.target.treated = true;
            this.target.mesh.material = this.field.materials.done;
            this.target.mesh.userData.treated = true;
            this.addLog("Treated plant");
            this.onTreated();
            this.target = null;
            this.sprayTime = 0;
          }
        }
      } else if (this.waypointIndex < this.waypoints.length) {
        if (this.goTo(this.waypoints[this.waypointIndex]!, dt) < 1.2) {
          this.waypointIndex++;
        }
      } else if (this.waypointIndex === this.waypoints.length) {
        this.waypointIndex++;
        const found = this.field.plants.filter((plant) => plant.found);
        const pests = found.filter((plant) => plant.kind === "pest").length;
        const diseases = found.filter((plant) => plant.kind === "disease").length;
        this.addLog(`SCAN DONE: ${pests} pest, ${diseases} disease`);
        this.voice.say("scanDone", {
          p: 3,
          cd: 0,
          vars: { a: swNum(pests), b: swNum(diseases) },
        });
      }
    }

    this.velocity.lerp(this.desired, ease(4, dt));
    const position = this.main.group.position;
    position.addScaledVector(this.velocity, dt);
    if (position.y < 1 || position.y > 30) {
      position.y = clamp(position.y, 1, 30);
      this.velocity.y = 0;
    }

    const lateral = -Math.sin(this.yaw) * this.velocity.x - Math.cos(this.yaw) * this.velocity.z;
    const strafe = Math.cos(this.yaw) * this.velocity.x - Math.sin(this.yaw) * this.velocity.z;
    const tiltK = ease(5, dt);
    this.main.group.rotation.x += (-lateral * 0.012 - this.main.group.rotation.x) * tiltK;
    this.main.group.rotation.z += (-strafe * 0.012 - this.main.group.rotation.z) * tiltK;
    position.y += Math.sin(this.clock.elapsedTime * 2) * 0.003;
    this.main.group.rotation.y = this.yaw;

    this.scanMain();
    if (spraying) this.spray.emit(this.main.group, this.velocity);

    this.wasSpray = spraying && this.mode === "MANUAL";

    let anySpray = spraying;
    for (const helper of this.helpers) {
      if (this.helperTick(helper, dt)) anySpray = true;
    }

    this.spray.update(dt);
    const tractorLevel =
      this.mode === "COMPARE" && this.tractor && !this.tractor.stats.finished ? 0.35 : 0;
    if (this.mode === "COMPARE") this.tractor.tick(dt);
    this.audio.tick(
      this.velocity.length(),
      anySpray,
      this.helpers.length + 1,
      this.voice.isBusy,
      tractorLevel,
    );
    this.chatter(dt, this.velocity.length());

    this.main.beam.position.y = -position.y / 2;
    this.main.beam.scale.set(position.y * 0.125, position.y, position.y * 0.125);

    this.updateCamera(dt);
    this.spray.setSize(this.helpers.length > 0 && this.mode !== "MANUAL" ? 0.5 : 0.12);

    this.hudTimer += dt;
    if (this.hudTimer >= 0.1) {
      this.hudTimer = 0;
      this.pushHud();
    }

    this.render();
  }

  private scanMain(): void {
    const position = this.main.group.position;
    this.field.scan(position, position.y * 0.5, (kind, x, z) => this.onFound(kind, x, z));
  }

  private goTo(target: THREE.Vector3, dt: number, speed = 28): number {
    this.tmp.subVectors(target, this.main.group.position);
    const distance = this.tmp.length();
    this.desired.copy(this.tmp).normalize().multiplyScalar(Math.min(speed, distance * 1.2));
    if (Math.hypot(this.tmp.x, this.tmp.z) > 1.5) {
      const wanted = yawTo(this.tmp.x, this.tmp.z);
      this.yaw += angleDelta(this.yaw, wanted) * ease(3, dt);
    }
    return distance;
  }

  private readonly tmp = new THREE.Vector3();
  private readonly tmp2 = new THREE.Vector3();

  private helperTick(helper: Helper, dt: number): boolean {
    let spraying = false;
    const position = helper.rig.group.position;
    helper.desired.set(0, 0, 0);

    const go = (target: THREE.Vector3): number => {
      this.tmp.subVectors(target, position);
      const distance = this.tmp.length();
      helper.desired
        .copy(this.tmp)
        .normalize()
        .multiplyScalar(Math.min(28, distance * 1.2));
      if (Math.hypot(this.tmp.x, this.tmp.z) > 1.5) {
        const wanted = yawTo(this.tmp.x, this.tmp.z);
        helper.yaw += angleDelta(helper.yaw, wanted) * ease(3, dt);
      }
      return distance;
    };

    if (
      (this.mode === "AUTOMATION" || this.mode === "COMPARE") &&
      !helper.target
    ) {
      let best: Plant | null = null;
      let bestDistance = Infinity;
      for (const plant of this.field.plants) {
        const data = plant.mesh.userData as { found: boolean; treated: boolean; claim: boolean };
        if (!data.found || data.treated || data.claim) continue;
        const distance = plant.mesh.position.distanceToSquared(position);
        if (distance < bestDistance) {
          bestDistance = distance;
          best = plant;
        }
      }
      if (best) {
        best.mesh.userData.claim = true;
        helper.target = best;
      }
    }

    if (helper.target) {
      this.targetPosition.copy(helper.target.mesh.position).setY(3);
      if (go(this.targetPosition) < 0.8) {
        spraying = true;
        helper.sprayTime += dt;
        if (helper.sprayTime > 0.8) {
          const plant = helper.target;
          helper.target = null;
          if (plant) {
            plant.treated = true;
            plant.mesh.material = this.field.materials.done;
            plant.mesh.userData.treated = true;
            this.addLog("Treated plant (swarm)");
            this.onTreated();
          }
          helper.sprayTime = 0;
        }
      }
    } else if (helper.wi < helper.waypoints.length) {
      if (go(helper.waypoints[helper.wi]!) < 1.2) helper.wi++;
    }

    helper.velocity.lerp(helper.desired, ease(4, dt));
    position.addScaledVector(helper.velocity, dt);
    position.y = clamp(position.y, 1, 30);

    const lateral = -Math.sin(helper.yaw) * helper.velocity.x - Math.cos(helper.yaw) * helper.velocity.z;
    const strafe = Math.cos(helper.yaw) * helper.velocity.x - Math.sin(helper.yaw) * helper.velocity.z;
    const k = ease(5, dt);
    helper.rig.group.rotation.x += (-lateral * 0.012 - helper.rig.group.rotation.x) * k;
    helper.rig.group.rotation.z += (-strafe * 0.012 - helper.rig.group.rotation.z) * k;
    helper.rig.group.rotation.y = helper.yaw;

    for (const prop of helper.rig.props) prop.rotation.y += 1;
    helper.rig.beam.position.y = -position.y / 2;
    helper.rig.beam.scale.set(position.y * 0.125, position.y, position.y * 0.125);

    this.field.scan(position, position.y * 0.5, (kind, x, z) => this.onFound(kind, x, z));
    if (spraying) this.spray.emit(helper.rig.group, helper.velocity);
    return spraying;
  }

  private updateCamera(dt: number): void {
    if (this.helpers.length > 0 && this.mode !== "MANUAL") {
      this.cameraTarget.set(0, 95, 100);
      this.camera.position.lerp(this.cameraTarget, ease(2, dt));
      this.tmp.set(0, 0, 5);
      this.camera.lookAt(this.tmp);
    } else {
      this.cameraTarget
        .set(Math.sin(this.yaw) * 12, 6, Math.cos(this.yaw) * 12)
        .add(this.main.group.position);
      this.camera.position.lerp(this.cameraTarget, ease(3, dt));
      this.camera.lookAt(this.main.group.position);
    }
  }

  private render(): void {
    const width = window.innerWidth;
    const height = window.innerHeight;
    if (this.mode === "COMPARE") {
      const halfWidth = width / 2;
      this.camera.aspect = halfWidth / height;
      this.compareCamera.aspect = halfWidth / height;
      this.camera.updateProjectionMatrix();
      this.compareCamera.updateProjectionMatrix();
      this.renderer.setScissorTest(true);
      this.renderer.setViewport(0, 0, halfWidth, height);
      this.renderer.setScissor(0, 0, halfWidth, height);
      this.renderer.render(this.scene, this.camera);
      this.renderer.setViewport(halfWidth, 0, halfWidth, height);
      this.renderer.setScissor(halfWidth, 0, halfWidth, height);
      this.renderer.render(this.scene, this.compareCamera);
      this.renderer.setScissorTest(false);
    } else {
      this.camera.aspect = width / height;
      this.camera.updateProjectionMatrix();
      this.renderer.setViewport(0, 0, width, height);
      this.renderer.render(this.scene, this.camera);
    }
  }

  // ---------------------------------------------------------------- modes / swarm

  private applyMode(mode: GameMode, quiet: boolean): void {
    this.mode = mode;
    this.waypointIndex = 0;
    this.target = null;

    if (!quiet) {
      this.voice.say(`mode_${mode}`, { p: 2, cd: 2 });
      this.audio.oneShot("mode", 0.5);
    }

    for (const plant of this.field.plants) {
      plant.mesh.userData.claim = false;
    }

    const rows = this.buildRows();
    const droneTotal = 1 + this.helpers.length;
    this.waypoints =
      mode === "MANUAL" ? [] : rows.filter((row, index) => index % droneTotal === 0).flat();

    for (const [index, helper] of this.helpers.entries()) {
      helper.waypoints =
        mode === "MANUAL"
          ? []
          : rows.filter((row, rowIndex) => rowIndex % droneTotal === index + 1).flat();
      helper.wi = 0;
      helper.target = null;
    }

    if (mode === "COMPARE" && this.tractor.stats.finished) this.tractor.restartRoute();

    if (!quiet) this.addLog(`Mode: ${mode}`);
    this.pushHud();
  }

  private buildRows(): THREE.Vector3[] {
    const rows: THREE.Vector3[] = [];
    let row = 0;
    for (let z = -55; z <= 55; z += 7, row++) {
      const xs = [-55, 55];
      if (row % 2 === 1) xs.reverse();
      rows.push(...xs.map((x) => new THREE.Vector3(x, 8, z)));
    }
    return rows;
  }

  private applyDroneCount(raw: number): void {
    const count = clamp(Math.floor(raw) || 1, 1, 50);
    while (this.helpers.length > count - 1) {
      const helper = this.helpers.pop();
      if (helper) this.scene.remove(helper.rig.group);
    }
    while (this.helpers.length < count - 1) {
      const rig = cloneDrone(this.main);
      rig.group.position
        .copy(this.main.group.position)
        .add(new THREE.Vector3((this.helpers.length + 1) * 3, 0, 0));
      this.scene.add(rig.group);
      this.helpers.push({
        rig,
        velocity: new THREE.Vector3(),
        desired: new THREE.Vector3(),
        yaw: 0,
        waypoints: [],
        wi: 0,
        target: null,
        sprayTime: 0,
      });
    }

    this.applyMode(this.mode, true);
    this.droneCount = count;
    this.addLog(`${count} drone(s) active`);
    if (count > 1) {
      this.voice.say("swarm", { p: 2, cd: 3, vars: { n: swNum(count) } });
    } else {
      this.voice.say("solo", { p: 2, cd: 3 });
    }
    this.pushHud();
  }

  // ---------------------------------------------------------------- voice events

  private onFound(kind: PlantKind, x: number, z: number): void {
    this.audio.oneShot("ping", 0.5);
    this.addLog(`${kind.toUpperCase()} at (${x.toFixed(0)},${z.toFixed(0)})`);
    const now = performance.now() / 1000;
    const recent = this.foundTimes.filter((time) => time > now - 3);
    recent.push(now);
    this.foundTimes.length = 0;
    this.foundTimes.push(...recent);
    if (this.foundTimes.length > 2) this.voice.say("many", { cd: 15 });
    else this.voice.say(kind, { cd: 4 });
  }

  private onTreated(): void {
    this.audio.oneShot("chime", 0.45);
    if (Math.random() < 0.5) this.voice.say("treated", { cd: 5 });
    if (
      !this.allDone &&
      this.field.plants.every((plant) => plant.kind === "ok" || plant.treated)
    ) {
      this.allDone = true;
      this.voice.say("allDone", { p: 3, cd: 0 });
    }
  }

  private chatter(dt: number, speed: number): void {
    if (!this.audio.isReady) return;
    const y = this.main.group.position.y;
    if (y > 24) this.voice.say("high", { cd: 40 });
    else if (y < 2.2 && this.mode === "MANUAL") this.voice.say("low", { cd: 30 });
    if (speed > 22) this.voice.say("fast", { cd: 35 });

    if (this.mode === "MANUAL" && speed < 0.3) {
      this.hoverTime += dt;
      if (this.hoverTime > 20) {
        this.hoverTime = 0;
        this.voice.say("hover", { cd: 40, p: 0 });
      }
    } else {
      this.hoverTime = 0;
    }

    if (this.mode === "COMPARE" && this.tractor) {
      if (this.tractor.stats.finished) {
        this.voice.say("tractorDone", { cd: 600, p: 2 });
      } else if (this.tractor.elapsed > 4) {
        this.voice.say("tractor", { cd: 16 });
      }
    }

    this.voice.tick(dt);
  }

  // ---------------------------------------------------------------- audio / voice

  private async speakVoice(text: string): Promise<void> {
    let bufferPromise = this.voiceBuffers.get(text);
    if (!bufferPromise) {
      bufferPromise = this.loadVoiceBuffer(text);
      this.voiceBuffers.set(text, bufferPromise);
      bufferPromise.catch(() => this.voiceBuffers.delete(text));
    }
    const buffer = await bufferPromise;
    await this.audio.playBuffer(buffer);
  }

  private loadVoiceBuffer(text: string): Promise<AudioBuffer> {
    return (async () => {
      const data = await this.audio.fetchTts(text);
      return this.audio.requireContext().decodeAudioData(data);
    })();
  }

  // ---------------------------------------------------------------- hud

  private pushHud(): void {
    const detected = this.field.plants.filter((plant) => plant.found).length;
    const treated = this.field.plants.filter((plant) => plant.treated).length;
    const totalInfected = this.field.plants.filter((plant) => plant.kind !== "ok").length;
    const compare = this.buildCompare();
    this.callbacks.onHud({
      mode: this.mode,
      altitude: this.main.group.position.y,
      detected,
      treated,
      totalInfected,
      droneCount: 1 + this.helpers.length,
      log: this.logLines.slice(0, 60),
      compareVisible: this.mode === "COMPARE",
      compare: this.mode === "COMPARE" ? compare : null,
      soundOn: !this.audio.isMuted,
      voiceOn: this.voiceOn,
      joystickConnected: this.joystickConnected,
      quality: this.quality,
    });
  }

  private buildCompare(): CompareStats {
    const droneCount = 1 + this.helpers.length;
    if (!this.tractor) {
      return {
        droneCount,
        droneSquashed: 0,
        droneCo2: 0,
        droneTargeted: 0,
        tractorSquashed: 0,
        tractorCo2: 0,
        finished: false,
      };
    }
    const stats = this.tractor.stats;
    return {
      droneCount,
      droneSquashed: 0,
      droneCo2: 0,
      droneTargeted: stats.droneTargeted,
      tractorSquashed: stats.squashed,
      tractorCo2: stats.co2,
      finished: stats.finished,
    };
  }
}

function browserSpeak(text: string): Promise<void> {
  return new Promise((resolve) => {
    if (!("speechSynthesis" in window)) return setTimeout(resolve, 2500);
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = "sw-KE";
    const voice = speechSynthesis.getVoices().find((candidate) => /^sw/i.test(candidate.lang));
    if (voice) utterance.voice = voice;
    utterance.onend = () => resolve();
    utterance.onerror = () => resolve();
    speechSynthesis.speak(utterance);
    setTimeout(resolve, 12000);
  });
}

function cancelSpeechSynthesis(): void {
  if ("speechSynthesis" in window) speechSynthesis.cancel();
}

