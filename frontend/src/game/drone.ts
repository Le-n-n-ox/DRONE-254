import * as THREE from "three";

export interface DroneRig {
  group: THREE.Group;
  props: THREE.Group[];
  beam: THREE.Mesh;
  spray: THREE.Mesh;
}

const standardMaterial = (color: number): THREE.MeshStandardMaterial =>
  new THREE.MeshStandardMaterial({ color, metalness: 0.3, roughness: 0.5 });

const TAG_PROP = "isProp";
const TAG_BEAM = "isBeam";
const TAG_SPRAY = "isSpray";

/** Builds the drone model exactly as the original (body, tank, camera, skids, arms, props, lights). */
export function createDrone(): DroneRig {
  const group = new THREE.Group();
  const bodyMaterial = standardMaterial(0x222222);
  const whiteMaterial = standardMaterial(0xf2f2f2);
  const orangeMaterial = standardMaterial(0xff6a00);

  const add = (
    geometry: THREE.BufferGeometry,
    material: THREE.Material,
    x = 0,
    y = 0,
    z = 0,
  ): THREE.Mesh => {
    const mesh = new THREE.Mesh(geometry, material);
    mesh.position.set(x, y, z);
    group.add(mesh);
    return mesh;
  };

  add(new THREE.SphereGeometry(0.7, 20, 14).scale(1, 0.4, 1.3), whiteMaterial);
  add(new THREE.CylinderGeometry(0.35, 0.3, 0.6, 14), orangeMaterial, 0, -0.4, 0);
  add(new THREE.SphereGeometry(0.14, 10, 8), bodyMaterial, 0, -0.15, -0.9);

  for (const side of [-1, 1]) {
    add(
      new THREE.CylinderGeometry(0.04, 0.04, 1.8, 6).rotateX(Math.PI / 2),
      bodyMaterial,
      side * 0.5,
      -0.85,
      0,
    );
    add(new THREE.CylinderGeometry(0.03, 0.03, 0.6, 6), bodyMaterial, side * 0.5, -0.55, 0);
  }

  const props: THREE.Group[] = [];
  const armPairs: Array<[number, number]> = [
    [1, 1],
    [1, -1],
    [-1, 1],
    [-1, -1],
  ];
  for (const [a, b] of armPairs) {
    const arm = add(
      new THREE.CylinderGeometry(0.05, 0.05, 1.6, 6).rotateZ(Math.PI / 2),
      bodyMaterial,
      a * 0.55,
      0,
      b * 0.55,
    );
    arm.rotation.y = Math.atan2(-b, a);
    add(new THREE.CylinderGeometry(0.12, 0.12, 0.2, 10), bodyMaterial, a, 0.08, b);
    const light = new THREE.Mesh(
      new THREE.SphereGeometry(0.05, 6, 6),
      new THREE.MeshBasicMaterial({ color: b < 0 ? 0x00ff00 : 0xff0000 }),
    );
    light.position.set(a, -0.05, b);
    group.add(light);

    const prop = new THREE.Group();
    prop.add(new THREE.Mesh(new THREE.BoxGeometry(1.1, 0.02, 0.1), bodyMaterial));
    prop.add(new THREE.Mesh(new THREE.BoxGeometry(0.1, 0.02, 1.1), bodyMaterial));
    prop.position.set(a, 0.2, b);
    prop.userData[TAG_PROP] = true;
    group.add(prop);
    props.push(prop);
  }

  const beam = new THREE.Mesh(
    new THREE.ConeGeometry(4, 1, 24, 1, true),
    new THREE.MeshBasicMaterial({
      color: 0x00ff00,
      transparent: true,
      opacity: 0.15,
      side: THREE.DoubleSide,
    }),
  );
  beam.userData[TAG_BEAM] = true;
  group.add(beam);

  const spray = new THREE.Mesh(
    new THREE.ConeGeometry(1, 1, 12, 1, true),
    new THREE.MeshBasicMaterial({ color: 0x66ccff, transparent: true, opacity: 0.5 }),
  );
  spray.userData[TAG_SPRAY] = true;
  spray.visible = false;
  group.add(spray);

  return { group, props, beam, spray };
}

function findByTag(parent: THREE.Object3D, tag: string): THREE.Object3D | undefined {
  const direct = parent.children.find((child) => child.userData[tag] === true);
  if (direct) return direct;
  for (const child of parent.children) {
    const found = findByTag(child, tag);
    if (found) return found;
  }
  return undefined;
}

/**
 * Lets the solid parts cast shadows.  The scan beam and spray cone stay
 * shadowless: they are translucent effects, and their shadows would read as
 * solid geometry on the ground.  Clones inherit the flags.
 */
export function enableDroneShadows(rig: DroneRig): void {
  rig.group.traverse((child) => {
    if ((child as THREE.Mesh).isMesh !== true) return;
    if (child.userData[TAG_BEAM] === true || child.userData[TAG_SPRAY] === true) return;
    (child as THREE.Mesh).castShadow = true;
  });
}

/** Clones a drone rig (sharing geometry/materials) for swarm members. */
export function cloneDrone(rig: DroneRig): DroneRig {
  const group = rig.group.clone(true) as THREE.Group;
  const props = group.children
    .filter((child): child is THREE.Group => child.userData[TAG_PROP] === true)
    .map((child) => child as THREE.Group);
  const beam = findByTag(group, TAG_BEAM) as THREE.Mesh;
  const spray = findByTag(group, TAG_SPRAY) as THREE.Mesh;
  return { group, props, beam, spray };
}