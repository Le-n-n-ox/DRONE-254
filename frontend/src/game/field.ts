import * as THREE from "three";
import { mergeGeometries } from "three/examples/jsm/utils/BufferGeometryUtils.js";

export type PlantKind = "ok" | "pest" | "disease";

export interface Plant {
  mesh: THREE.Mesh;
  kind: PlantKind;
  found: boolean;
  treated: boolean;
  claim: boolean;
  squashed: boolean;
}

export interface FieldMaterials {
  ok: THREE.MeshLambertMaterial;
  pest: THREE.MeshLambertMaterial;
  disease: THREE.MeshLambertMaterial;
  done: THREE.MeshLambertMaterial;
  squashed: THREE.MeshLambertMaterial;
}

export const FIELD_SIZE = 60;
export const FIELD_HALF = FIELD_SIZE - 5; // -55 .. 55
export const COMPARE_OFFSET = 150;

export function createMaterials(): FieldMaterials {
  const lambert = (color: number) =>
    new THREE.MeshLambertMaterial({ color, side: THREE.DoubleSide });
  return {
    ok: lambert(0x3fa535),
    pest: lambert(0xd4c21a),
    disease: lambert(0x7a3b12),
    done: lambert(0x00ffaa),
    squashed: lambert(0x6b5a2a),
  };
}

/** The merged corn plant: stem, leaves and a tuft on top (same geometry as the original). */
export function createPlantGeometry(): THREE.BufferGeometry {
  const parts: THREE.BufferGeometry[] = [
    new THREE.CylinderGeometry(0.03, 0.05, 1.9, 5).translate(0, 0.95, 0),
    new THREE.ConeGeometry(0.07, 0.35, 4).translate(0, 2.05, 0),
  ];
  for (let i = 0; i < 7; i++) {
    parts.push(
      new THREE.SphereGeometry(0.5, 6, 4)
        .scale(0.1, 0.015, 1)
        .translate(0, 0, 0.5)
        .rotateX(-0.5 - i * 0.05)
        .rotateY(i * 2.4)
        .translate(0, 0.25 + i * 0.22, 0),
    );
  }
  const merged = mergeGeometries(parts);
  if (!merged) throw new Error("failed to merge plant geometry");
  return merged;
}

export function randomKind(): PlantKind {
  const r = Math.random();
  if (r < 0.04) return "pest";
  if (r < 0.07) return "disease";
  return "ok";
}

function addField(
  scene: THREE.Scene,
  offsetX: number,
  materials: FieldMaterials,
  geometry: THREE.BufferGeometry,
  target: Plant[],
): void {
  const soil = new THREE.Mesh(
    new THREE.PlaneGeometry(FIELD_SIZE * 2, FIELD_SIZE * 2),
    new THREE.MeshLambertMaterial({ color: 0x6b4a2b }),
  );
  soil.rotation.x = -Math.PI / 2;
  soil.position.x = offsetX;
  soil.receiveShadow = true;
  scene.add(soil);

  const ridgeMaterial = new THREE.MeshLambertMaterial({ color: 0x5a3c22 });
  for (let z = -FIELD_HALF + 5; z < FIELD_HALF - 5; z += 3) {
    const ridge = new THREE.Mesh(new THREE.BoxGeometry(FIELD_SIZE * 2 - 6, 0.15, 0.8), ridgeMaterial);
    ridge.position.set(offsetX, 0.07, z);
    ridge.receiveShadow = true;
    scene.add(ridge);
  }

  for (let x = -FIELD_HALF + 5; x < FIELD_HALF - 5; x += 2) {
    for (let z = -FIELD_HALF + 5; z < FIELD_HALF - 5; z += 3) {
      const kind = randomKind();
      const mesh = new THREE.Mesh(geometry, materials.ok);
      mesh.position.set(offsetX + x + Math.random() * 0.4, 0.1, z);
      mesh.rotation.y = Math.random() * 6.3;
      mesh.scale.setScalar(0.8 + Math.random() * 0.4);
      // No shadows for the ~3,300 plants: the shadow pass costs more frames
      // than their sub-pixel shadows are worth on software GL.  The drone,
      // tractor, fence and pad still cast.
      mesh.castShadow = false;
      mesh.userData = { kind, found: false, treated: false, claim: false, squashed: false };
      scene.add(mesh);
      target.push({
        mesh,
        kind,
        found: false,
        treated: false,
        claim: false,
        squashed: false,
      });
    }
  }

  addFence(scene, offsetX);
  addHomePad(scene, offsetX);
}

const FENCE_STEP = 11;

/** Wooden fence posts and rails around the field edge (the geofence). */
function addFence(scene: THREE.Scene, offsetX: number): void {
  const wood = new THREE.MeshLambertMaterial({ color: 0x7a5c3a });
  const postGeometry = new THREE.BoxGeometry(0.25, 1.2, 0.25);
  const span = FIELD_HALF * 2;
  for (let side = 0; side < 4; side++) {
    for (let step = 0; step <= span; step += FENCE_STEP) {
      const along = -FIELD_HALF + Math.min(step, span);
      const post = new THREE.Mesh(postGeometry, wood);
      if (side === 0) post.position.set(offsetX + along, 0.6, -FIELD_HALF);
      else if (side === 1) post.position.set(offsetX + along, 0.6, FIELD_HALF);
      else if (side === 2) post.position.set(offsetX - FIELD_HALF, 0.6, along);
      else post.position.set(offsetX + FIELD_HALF, 0.6, along);
      post.castShadow = true;
      scene.add(post);
    }
    for (const height of [0.45, 0.85]) {
      const horizontal = side < 2;
      const rail = new THREE.Mesh(
        horizontal ? new THREE.BoxGeometry(span, 0.08, 0.08) : new THREE.BoxGeometry(0.08, 0.08, span),
        wood,
      );
      if (side === 0) rail.position.set(offsetX, height, -FIELD_HALF);
      else if (side === 1) rail.position.set(offsetX, height, FIELD_HALF);
      else if (side === 2) rail.position.set(offsetX - FIELD_HALF, height, 0);
      else rail.position.set(offsetX + FIELD_HALF, height, 0);
      rail.castShadow = true;
      scene.add(rail);
    }
  }
}

/** Launch/landing pad at the field home corner, where the drone spawns. */
function addHomePad(scene: THREE.Scene, offsetX: number): void {
  const pad = new THREE.Mesh(
    new THREE.CircleGeometry(2.2, 28),
    new THREE.MeshLambertMaterial({ color: 0x3d3d3d }),
  );
  pad.rotation.x = -Math.PI / 2;
  pad.position.set(offsetX - FIELD_HALF, 0.03, -FIELD_HALF);
  pad.receiveShadow = true;
  scene.add(pad);
  const ring = new THREE.Mesh(
    new THREE.RingGeometry(1.7, 2.2, 28),
    new THREE.MeshBasicMaterial({ color: 0xff6a00, side: THREE.DoubleSide }),
  );
  ring.rotation.x = -Math.PI / 2;
  ring.position.set(offsetX - FIELD_HALF, 0.05, -FIELD_HALF);
  scene.add(ring);
}

export class Field {
  readonly scene: THREE.Scene;
  readonly plants: Plant[] = [];
  readonly tractorPlants: Plant[] = [];
  readonly materials: FieldMaterials;
  private readonly geometry: THREE.BufferGeometry;

  constructor(scene: THREE.Scene) {
    this.scene = scene;
    this.materials = createMaterials();
    this.geometry = createPlantGeometry();

    const grass = new THREE.Mesh(
      new THREE.PlaneGeometry(600, 600),
      new THREE.MeshLambertMaterial({ color: 0x4f8a2f }),
    );
    grass.rotation.x = -Math.PI / 2;
    grass.position.z = -0.02;
    grass.receiveShadow = true;
    scene.add(grass);

    addField(scene, 0, this.materials, this.geometry, this.plants);
    addField(scene, COMPARE_OFFSET, this.materials, this.geometry, this.tractorPlants);
  }

  distanceXZ(a: THREE.Vector3 | { x: number; z: number }, b: THREE.Vector3 | { x: number; z: number }): number {
    return Math.hypot(a.x - b.x, a.z - b.z);
  }

  /** Scan for untreated pests/diseases inside the radius, in world XZ. */
  scan(
    position: THREE.Vector3,
    radius: number,
    onFound: (kind: PlantKind, x: number, z: number) => void,
  ): void {
    for (const plant of this.plants) {
      const data = plant.mesh.userData as { found: boolean; kind: PlantKind };
      if (data.found || data.kind === "ok") continue;
      if (this.distanceXZ(plant.mesh.position, position) >= radius) continue;
      data.found = true;
      plant.found = true;
      plant.mesh.material = this.materials[data.kind] as THREE.Material;
      onFound(data.kind, plant.mesh.position.x, plant.mesh.position.z);
    }
  }

  /** Treat every untreated non-ok plant within radius, and report how many. */
    treat(
      position: THREE.Vector3,
      radius: number,
      onTreated: () => void,
      onEach?: (x: number, z: number) => void,
    ): number {
      let count = 0;
      for (const plant of this.plants) {
        const data = plant.mesh.userData as { kind: PlantKind; found: boolean; treated: boolean };
        if (data.kind === "ok" || data.treated) continue;
        if (this.distanceXZ(plant.mesh.position, position) >= radius) continue;
        data.found = true;
        data.treated = true;
        plant.found = true;
        plant.treated = true;
        plant.mesh.material = this.materials.done;
        onTreated();
        onEach?.(plant.mesh.position.x, plant.mesh.position.z);
        count++;
      }
      return count;
    }

  findUntreated(): Plant | undefined {
    return this.plants.find(
      (plant) => plant.found && !plant.treated && !plant.mesh.userData.claim,
    );
  }
}