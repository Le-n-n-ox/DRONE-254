import * as THREE from "three";

const NOZZLES: ReadonlyArray<readonly [number, number]> = [
  [1, 1],
  [1, -1],
  [-1, 1],
  [-1, -1],
];

/** 15000 spray droplets with gravity and drag, reused with a ring buffer. */
export class SprayParticles {
  private readonly positions: Float32Array;
  private readonly velocities: Float32Array;
  private readonly points: THREE.Points;
  private readonly count: number;
  private index = 0;

  constructor(scene: THREE.Scene, count = 15000) {
    this.count = count;
    this.positions = new Float32Array(count * 3).fill(-99);
    this.velocities = new Float32Array(count * 3);
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.BufferAttribute(this.positions, 3));
    this.points = new THREE.Points(
      geometry,
      new THREE.PointsMaterial({
        color: 0xd8f0ff,
        size: 0.12,
        transparent: true,
        opacity: 0.55,
        depthWrite: false,
      }),
    );
    this.points.frustumCulled = false;
    scene.add(this.points);
  }

  emit(from: THREE.Object3D, velocity: THREE.Vector3, perNozzle = 14): void {
    from.updateMatrixWorld();
    for (const [a, b] of NOZZLES) {
      const nozzle = new THREE.Vector3(a * 0.9, -0.15, b * 0.9);
      const world = from.localToWorld(nozzle.clone());
      for (let k = 0; k < perNozzle; k++) {
        const i = this.index * 3;
        this.index = (this.index + 1) % this.count;
        this.positions[i] = world.x;
        this.positions[i + 1] = world.y;
        this.positions[i + 2] = world.z;
        this.velocities[i] = velocity.x + (Math.random() - 0.5) * 2.5;
        this.velocities[i + 1] = -4 - Math.random() * 3;
        this.velocities[i + 2] = velocity.z + (Math.random() - 0.5) * 2.5;
      }
    }
  }

  update(dt: number): void {
    const positions = this.positions;
    const velocities = this.velocities;
    for (let i = 0; i < positions.length; i += 3) {
      if (positions[i + 1]! < -50) continue;
      velocities[i + 1]! -= 9.8 * dt;
      velocities[i]! *= 0.97;
      velocities[i + 2]! *= 0.97;
      positions[i]! += velocities[i]! * dt;
      positions[i + 1]! += velocities[i + 1]! * dt;
      positions[i + 2]! += velocities[i + 2]! * dt;
      if (positions[i + 1]! < 0.05) positions[i + 1] = -99;
    }
    const position = this.points.geometry.attributes.position as THREE.BufferAttribute;
    position.needsUpdate = true;
  }

  setSize(size: number): void {
    (this.points.material as THREE.PointsMaterial).size = size;
  }
}

/** 1500-particle exhaust smoke for the comparison tractor. */
export class SmokeParticles {
  private readonly positions: Float32Array;
  private readonly velocities: Float32Array;
  private readonly points: THREE.Points;
  private readonly count: number;
  private index = 0;

  constructor(scene: THREE.Scene, count = 1500) {
    this.count = count;
    this.positions = new Float32Array(count * 3).fill(-99);
    this.velocities = new Float32Array(count * 3);
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute("position", new THREE.BufferAttribute(this.positions, 3));
    this.points = new THREE.Points(
      geometry,
      new THREE.PointsMaterial({
        color: 0x3a3a3a,
        size: 1.3,
        transparent: true,
        opacity: 0.35,
        depthWrite: false,
      }),
    );
    this.points.frustumCulled = false;
    scene.add(this.points);
  }

  spawn(x: number, y: number, z: number, heading: number): void {
    for (let k = 0; k < 3; k++) {
      const i = this.index * 3;
      this.index = (this.index + 1) % this.count;
      const spread = 1.5 + Math.random();
      this.positions[i] = x;
      this.positions[i + 1] = y;
      this.positions[i + 2] = z;
      this.velocities[i] = Math.sin(heading) * spread + (Math.random() - 0.5) * 0.4;
      this.velocities[i + 1] = 1.2 + Math.random();
      this.velocities[i + 2] = Math.cos(heading) * spread + (Math.random() - 0.5) * 0.4;
    }
  }

  update(dt: number): void {
    const positions = this.positions;
    const velocities = this.velocities;
    for (let i = 0; i < positions.length; i += 3) {
      if (positions[i + 1]! < -50) continue;
      positions[i]! += velocities[i]! * dt;
      positions[i + 1]! += velocities[i + 1]! * dt;
      positions[i + 2]! += velocities[i + 2]! * dt;
      if (positions[i + 1]! > 18) positions[i + 1] = -99;
    }
    const attribute = this.points.geometry.getAttribute("position")!;
    attribute.needsUpdate = true;
  }
}