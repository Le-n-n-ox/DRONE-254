import * as THREE from "three";
import { COMPARE_OFFSET, FIELD_HALF, type Plant } from "./field";
import { ease } from "./physics";
import { SmokeParticles } from "./particles";

export interface TractorStats {
  squashed: number;
  co2: number;
  finished: boolean;
  droneTargeted: number;
}

export interface TractorOptions {
  scene: THREE.Scene;
  plants: Plant[];
  mainPlants: Plant[];
  camera: THREE.PerspectiveCamera;
  squashedMaterial: THREE.Material;
}

/**
 * The comparison tractor: identical second field, waypoint route, wheel squashing,
 * exhaust smoke, CO2 output and a chase camera. Port of the original tractor code.
 */
export class Tractor {
  readonly group = new THREE.Group();
  readonly camera: THREE.PerspectiveCamera;
  private readonly plants: Plant[];
  private readonly mainPlants: Plant[];
  private readonly wheels: THREE.Vector3[] = [];
  private readonly waypoints: THREE.Vector3[] = [];
  private readonly smoke: SmokeParticles;
  private readonly tmp = new THREE.Vector3();
  private readonly tmp2 = new THREE.Vector3();
  private readonly squashedMaterial: THREE.Material;
  private waypointIndex = 0;
  private head = 0;
  private co2 = 0;
  private squashed = 0;
  private time = 0;

  constructor(options: TractorOptions) {
    this.plants = options.plants;
    this.mainPlants = options.mainPlants;
    this.camera = options.camera;
    this.squashedMaterial = options.squashedMaterial;
    this.smoke = new SmokeParticles(options.scene);

    const material = (color: number) => new THREE.MeshLambertMaterial({ color });
    const add = (
      geometry: THREE.BufferGeometry,
      mat: THREE.Material,
      x: number,
      y: number,
      z: number,
    ): THREE.Mesh => {
      const mesh = new THREE.Mesh(geometry, mat);
      mesh.position.set(x, y, z);
      this.group.add(mesh);
      return mesh;
    };

    add(new THREE.BoxGeometry(3.2, 1.2, 1.6), material(0x2e7d32), 0.3, 1.4, 0);
    add(new THREE.BoxGeometry(1.4, 1.6, 1.6), material(0x1b5e20), -0.8, 2.8, 0);
    add(new THREE.CylinderGeometry(0.08, 0.08, 1.2, 8), material(0x222222), 1.2, 2.5, 0.5);
    add(new THREE.BoxGeometry(0.2, 0.1, 12), material(0x999999), -2.2, 1.2, 0);

    for (const [x, radius] of [
      [-0.9, 0.9],
      [1.3, 0.55],
    ] as const) {
      for (const z of [-1.5, 1.5]) {
        add(
          new THREE.CylinderGeometry(radius, radius, 0.6, 16).rotateX(Math.PI / 2),
          material(0x111111),
          x,
          radius,
          z,
        );
        this.wheels.push(new THREE.Vector3(x, 0, z));
      }
    }

    let row = 0;
    for (let z = -FIELD_HALF + 6; z <= FIELD_HALF - 6; z += 12, row++) {
      const xs = [COMPARE_OFFSET - FIELD_HALF + 3, COMPARE_OFFSET + FIELD_HALF - 3];
      if (row % 2 === 1) xs.reverse();
      for (const x of xs) this.waypoints.push(new THREE.Vector3(x, 0, z));
    }

    this.group.position.copy(this.waypoints[0]!);
    options.scene.add(this.group);
  }

  restartRoute(): void {
    this.waypointIndex = 0;
    this.group.position.copy(this.waypoints[0]!);
  }

  get stats(): TractorStats {
    return {
      squashed: this.squashed,
      co2: this.co2,
      finished: this.waypointIndex >= this.waypoints.length,
      droneTargeted: this.mainPlants.filter((plant) => plant.treated).length,
    };
  }

  tick(dt: number): void {
    if (this.waypointIndex < this.waypoints.length) {
      const target = this.waypoints[this.waypointIndex]!;
      this.tmp.subVectors(target, this.group.position);
      this.tmp.y = 0;
      const distance = this.tmp.length();
      if (distance < 0.5) {
        this.waypointIndex++;
      } else {
        let heading = Math.atan2(-this.tmp.z, this.tmp.x) - this.head;
        heading = Math.atan2(Math.sin(heading), Math.cos(heading));
        this.head += heading * ease(4, dt);
        const speed = Math.abs(heading) > 0.3 ? 2 : 5;
        this.group.position.x += Math.cos(this.head) * speed * dt;
        this.group.position.z -= Math.sin(this.head) * speed * dt;
      }

      this.group.rotation.y = this.head;
      this.group.updateMatrixWorld();
      this.time += dt;
      this.co2 += 0.011 * dt;

      for (const wheel of this.wheels) {
        this.group.localToWorld(this.tmp2.copy(wheel));
        for (const plant of this.plants) {
          if (plant.squashed) continue;
          const position = plant.mesh.position;
          if (
            Math.abs(position.x - this.tmp2.x) < 0.9 &&
            Math.abs(position.z - this.tmp2.z) < 0.7
          ) {
            plant.squashed = true;
            plant.mesh.userData.squashed = true;
            plant.mesh.material = this.squashedMaterial;
            plant.mesh.scale.y = 0.12;
            plant.mesh.rotation.z = 1.2;
            this.squashed++;
          }
        }
      }

      this.group.localToWorld(this.tmp2.set(1.2, 3.1, 0.5));
      this.smoke.spawn(this.tmp2.x, this.tmp2.y, this.tmp2.z, this.head);

      this.tmp
        .set(
          -Math.cos(this.head) * 10 - Math.sin(this.head) * 10,
          12,
          Math.sin(this.head) * 10 - Math.cos(this.head) * 10,
        )
        .add(this.group.position);
      this.camera.position.lerp(this.tmp, ease(3, dt));
      this.camera.lookAt(this.group.position);
      this.smoke.update(dt);
    }
  }

  get elapsed(): number {
    return this.time;
  }
}