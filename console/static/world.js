// One world with persistent, independently pickable server islands.
import * as T from './three.module.js';
import { RoundedBoxGeometry } from './RoundedBoxGeometry.js';
import { arrange as placement } from './topology.js';
import { createRacks } from './racks.js';
import { gestures } from './gestures.js';
import { tower } from './tower.js';
import { workstation, repository } from './workstation.js';

const TAU = Math.PI * 2,
  V = T.Vector3;
const rad = (v) => (v * Math.PI) / 180;
const tilt = rad(31),
  heading = rad(30);
const defaultView = (x, y, z) =>
  new V(x * Math.cos(heading) + z * Math.sin(heading), y, -x * Math.sin(heading) + z * Math.cos(heading));
const mats = new Map(),
  geometry = new Map();
let seed = 267;
const random = () => {
  seed = (1664525 * seed + 1013904223) >>> 0;
  return seed / 4294967296;
};
function mat(c) {
  if (c?.isMaterial) return c;
  if (!mats.has(c)) mats.set(c, new T.MeshStandardMaterial({ color: c, roughness: 0.72, metalness: 0.035 }));
  return mats.get(c);
}
function geo(key, factory) {
  if (!geometry.has(key)) geometry.set(key, factory());
  return geometry.get(key);
}
function add(parent, g, x, y, z, c) {
  const mesh = new T.Mesh(g, mat(c));
  mesh.position.set(x, y, z);
  mesh.castShadow = !mesh.material.transparent;
  mesh.receiveShadow = true;
  parent.add(mesh);
  return mesh;
}
function box(p, x, y, z, w, h, d, c, r = 0) {
  const g = geo([w, h, d, r].join('/'), () =>
    r ? new RoundedBoxGeometry(w, h, d, r > 0.055 ? 3 : 1, r) : new T.BoxGeometry(w, h, d),
  );
  return add(p, g, x, y, z, c);
}
function cylinder(p, x, y, z, rt, rb, h, c, n = 32) {
  return add(
    p,
    geo('c' + [rt, rb, h, n], () => new T.CylinderGeometry(rt, rb, h, n)),
    x,
    y,
    z,
    c,
  );
}
function ball(p, x, y, z, r, c) {
  return add(
    p,
    geo('b' + r, () => new T.SphereGeometry(r, 14, 9)),
    x,
    y,
    z,
    c,
  );
}
export const kit = { box, cylinder, ball, mat, bake };
const vector = (p, x, y, z) => {
  const a = new T.Group();
  a.position.set(x, y, z);
  p.add(a);
  return a;
};
const brass = '#eeb668',
  sea = '#2cb49b',
  dark = '#254845',
  cream = '#ffffea';
function light(c) {
  return new T.MeshBasicMaterial({ color: c });
}
const glow = light('#94ffe7'),
  mist = light('#d8fff1');

// Collapse stationary details by material to keep the environment light on a laptop.
function bake(group) {
  group.updateWorldMatrix(true, true);
  const inverse = group.matrixWorld.clone().invert();
  const buckets = new Map(),
    moving = group.userData.animatedParts || [];
  function walk(o) {
    if (moving.includes(o) || o.isInstancedMesh || o.userData.dynamic) return;
    if (
      o.isMesh &&
      o.material?.isMeshStandardMaterial &&
      !o.material.transparent &&
      o.geometry.attributes.normal &&
      !o.geometry.attributes.color &&
      !o.material.map &&
      !o.material.normalMap
    ) {
      if (!buckets.has(o.material)) buckets.set(o.material, []);
      buckets.get(o.material).push(o);
    }
    o.children.forEach(walk);
  }
  walk(group);
  buckets.forEach((meshes, material) => {
    if (meshes.length < 2) return;
    const pos = [],
      norm = [],
      ids = [];
    let off = 0;
    for (const mesh of meshes) {
      const m = new T.Matrix4().multiplyMatrices(inverse, mesh.matrixWorld);
      const n = new T.Matrix3().getNormalMatrix(m);
      const g = mesh.geometry,
        v = new V(),
        a = g.attributes.position,
        b = g.attributes.normal;
      for (let i = 0; i < a.count; i++) {
        v.fromBufferAttribute(a, i).applyMatrix4(m);
        pos.push(v.x, v.y, v.z);
        v.fromBufferAttribute(b, i).applyNormalMatrix(n);
        norm.push(v.x, v.y, v.z);
      }
      if (g.index) for (const id of g.index.array) ids.push(off + id);
      else for (let i = 0; i < a.count; i++) ids.push(off + i);
      off += a.count;
      if (mesh.children.length === 0) mesh.removeFromParent();
      else mesh.material = new T.MeshBasicMaterial({ visible: false });
    }
    const g = new T.BufferGeometry();
    g.setAttribute('position', new T.Float32BufferAttribute(pos, 3));
    g.setAttribute('normal', new T.Float32BufferAttribute(norm, 3));
    g.setIndex(ids);
    add(group, g, 0, 0, 0, material);
  });
}
function blob(p, x, y, z, w, h, d, color, detail = 0) {
  const mesh = add(
    p,
    geo('leaf' + detail, () => new T.DodecahedronGeometry(1, detail)),
    x,
    y,
    z,
    color,
  );
  mesh.scale.set(w, h, d);
  mesh.rotation.set(random() * 0.15, random() * 2, random() * 0.16);
  return mesh;
}
const foliage = ['#3caa79', '#238d6b', '#72bf73', '#bacf6b', '#187b63'];
function tree(p, x, z, h, index = 0) {
  cylinder(p, x, h * 0.21, z, 0.045, 0.072, h * 0.45, '#906d43', 8);
  const y = h * 0.66;
  const color = foliage[index % foliage.length];
  if (index % 2 === 0) {
    blob(p, x, y, z, h * 0.185, h * 0.485, h * 0.185, color, 1);
    blob(p, x - 0.04, y - 0.1, z + 0.02, h * 0.17, h * 0.3, h * 0.17, color);
  } else {
    for (let i = 0; i < 3; i++)
      cylinder(p, x, h * (0.42 + 0.19 * i), z, 0.015, h * (0.272 - 0.06 * i), h * 0.52, color, 9);
  }
}
function garden(p, w, d, central, spacious) {
  // Lilies, evergreens, grass, rocks and retaining walls.
  const a = w / 2,
    b = d / 2;
  for (let i = 0; i < (central ? 6 : 3); i++) {
    const x = (i % 2 ? 1 : -1) * (a - 0.28 - random() * 0.12),
      z = -b + 0.32 + Math.floor(i / 2) * 0.38;
    tree(p, x, z, (central ? 1.06 : 0.84) * (0.63 + random() * 0.77), i + 1);
  }
  for (let i = 0; i < 38; i++) {
    const side = i % 2 ? 1 : -1;
    const x = side * (a - 0.13 - random() * (spacious ? 0.14 : 0.24)),
      z = (random() * 2 - 1) * (b - 0.25);
    const s = 0.056 + random() * 0.145;
    blob(
      p,
      x,
      s * 0.53,
      z,
      s,
      s * (0.63 + random() * 0.81),
      s * 0.93,
      i % 7 === 0 ? '#b9bdab' : foliage[i % 5],
    );
    if (i % 4 === 0) blob(p, x - 0.05, s * 1.41, z, 0.049, 0.043, 0.049, i % 8 ? '#fff3c9' : '#ffb239');
  }
  for (const s of [-1, 1]) {
    for (let i = 0; i < 8; i++) {
      const x = s * (0.76 + random() * (a - 0.9)),
        z = b - 0.18 - random() * 0.16,
        r = 0.05 + random() * 0.12;
      blob(p, x, r * 0.52, z, r, r * 0.75, r * 0.87, foliage[i % 5]);
      if (i % 3 === 0) blob(p, x, r, z - 0.045, 0.044, 0.05, 0.044, '#fff5b4');
    }
    for (let i = 0; i < 5; i++) {
      const len = 0.09 + random() * 0.45,
        x = s * (a * 0.64 + 0.07 * i);
      for (let j = 0; j < Math.ceil(len / 0.1); j++)
        blob(p, x + j * 0.012, -0.08 - j * 0.085, b - 0.02, 0.08, 0.105, 0.068, foliage[(i + j) % 3]);
    }
  }
}
function platform(w, d, id) {
  const p = new T.Group(),
    big = id === 'eden';
  box(p, 0, -0.69, 0, w - 0.55, 0.42, d - 0.55, '#527d78', 0.2);
  box(p, 0, -0.535, 0, w - 0.2, 0.28, d - 0.2, '#284e4b', 0.13);
  box(p, 0, -0.428, 0, w - 0.1, 0.051, d - 0.1, '#8bdcca', 0.025);
  box(p, 0, -0.29, 0, w, 0.29, d, '#e1e4ce', 0.122);
  box(p, 0, -0.095, 0, w - 0.042, 0.19, d - 0.042, '#87bf78', 0.085);
  box(p, 0, -0.038, 0, w - 0.17, 0.078, d - 0.17, '#a9d684', 0.039);
  // Ceramic assembly pad and little steps.
  const padW = w - (big ? 1.33 : 0.8),
    padD = d - (big ? 1.27 : 0.7);
  box(p, 0, 0.026, 0, padW, 0.135, padD, '#a8b7a3', 0.065);
  box(p, 0, 0.094, 0, padW - 0.075, 0.073, padD - 0.075, '#fbf8e6', 0.036);
  for (let i = 0; i < 3; i++)
    box(
      p,
      0,
      0.058 - i * 0.025,
      padD * 0.5 + 0.03 + i * 0.135,
      0.99 - i * 0.08,
      0.068,
      0.119,
      '#f3edcf',
      0.028,
    );
  for (let i = 0; i < 7; i++)
    box(p, (i - 3) * 0.129, -0.293, d / 2, 0.081, 0.05, 0.032, i === 1 || i === 2 ? sea : dark, 0.016);
  for (const s of [-1, 1]) {
    box(p, s * (w / 2 - 0.47), -0.303, d / 2, 0.133, 0.16, 0.053, brass, 0.019);
    box(p, s * (w / 2 - 0.47), -0.303, d / 2 + 0.03, 0.07, 0.07, 0.022, '#fff1c5', 0.012);
  }
  garden(p, w, d, big, id === 'fleet');
  // Recessed maintenance panels and edge seams remain visible during a full orbit.
  box(p, 0, -0.883, 0, w - 0.94, 0.118, d - 0.93, '#355d56', 0.055);
  box(p, 0, -0.944, 0, w - 1.11, 0.041, d - 1.1, '#6a9586', 0.018);
  for (const x of [-1, 1]) {
    for (const z of [-1, 1]) {
      cylinder(p, x * (w * 0.5 - 0.735), -0.963, z * (d * 0.5 - 0.76), 0.074, 0.074, 0.038, brass, 12);
      box(p, x * (w * 0.5 - 0.054), -0.3, z * (d * 0.5 - 0.48), 0.11, 0.104, 0.18, '#b4b798', 0.022);
    }
    for (let i = 0; i < 6; i++)
      box(p, x * (w * 0.5 - 0.02), -0.3, (i - 2.5) * 0.136, 0.055, 0.064, 0.071, '#456354', 0.013);
  }
  for (let i = -1; i <= 1; i++) box(p, i * 0.2, -0.3, -d / 2, 0.132, 0.068, 0.04, i ? dark : brass, 0.012);
  bake(p);
  return p;
}
function archive() {
  const root = new T.Group(),
    disks = [],
    lights = [];
  const bezel = new T.MeshStandardMaterial({ color: '#3b746c', metalness: 0.26, roughness: 0.37 });
  for (let i = 0; i < 3; i++) {
    const disk = vector(root, 0, 0.235 + i * 0.414, 0);
    disks.push(disk);
    cylinder(disk, 0, 0.007, 0, 0.859, 0.868, 0.314, '#f3f2de', 56);
    cylinder(disk, 0, 0.162, 0, 0.879, 0.879, 0.053, '#b7d4be', 56);
    cylinder(disk, 0, -0.18, 0, 0.846, 0.846, 0.086, dark, 56);
    cylinder(disk, 0, -0.176, 0, 0.851, 0.851, 0.023, glow, 56);
    for (let n = 0; n < 4; n++) {
      const side = vector(disk, 0, 0, 0);
      side.rotation.y = (n * Math.PI) / 2;
      box(side, 0, 0, 0.853, 0.456, 0.136, 0.065, bezel, 0.032);
      for (let j = 0; j < 3; j++) {
        const lens = box(side, (j - 1) * 0.118, 0, 0.89, 0.075, 0.039, 0.023, j === 2 ? brass : glow, 0.01);
        lights.push(lens);
      }
      side.rotation.y += 0.21;
      for (let j = 0; j < 5; j++) {
        const angle = 0.55 + j * 0.12;
        box(
          side,
          Math.sin(angle) * 0.865,
          0.015,
          Math.cos(angle) * 0.865,
          0.032,
          0.093,
          0.017,
          '#9bafa3',
          0.007,
        ).rotation.y = angle;
      }
    }
    bake(disk);
  }
  const cap = vector(root, 0, 1.3, 0);
  cylinder(cap, 0, 0, 0, 0.76, 0.76, 0.074, bezel, 56);
  cylinder(cap, 0, 0.052, 0, 0.665, 0.665, 0.053, '#d7e6cc', 56);
  const lens = vector(cap, 0, 0.424, 0);
  lens.rotation.y = 0.35;
  cylinder(lens, 0, 0, 0, 0.47, 0.47, 0.149, '#27473e', 56).rotation.x = Math.PI / 2;
  for (const sign of [-1, 1]) {
    const face = vector(lens, 0, 0, 0);
    face.rotation.y = sign < 0 ? Math.PI : 0;
    cylinder(face, 0, 0, 0.078, 0.405, 0.405, 0.032, sea, 48).rotation.x = Math.PI / 2;
    add(face, new T.TorusGeometry(0.426, 0.015, 8, 48), 0, 0, 0.065, brass);
    box(face, 0.069, 0, 0.108, 0.103, 0.414, 0.048, cream, 0.023).rotation.z = -0.785;
    box(face, -0.127, -0.063, 0.108, 0.1, 0.245, 0.049, cream, 0.022).rotation.z = 0.76;
  }
  bake(cap);
  root.userData.animatedParts = [...disks, cap];
  root.userData.tick = (t, active) => {
    disks.forEach((disk, i) => {
      disk.position.y = 0.235 + i * (0.414 + active * 0.115);
      disk.rotation.y = Math.sin(t * 0.78 + i * 0.96) * (0.058 + active * 0.25);
    });
    cap.position.y = 1.3 + active * 0.334 + Math.sin(t * 1.35) * 0.019;
    cap.rotation.y = Math.sin(t * 0.9) * (0.085 + active * 0.33);
    lights.forEach((lens, i) => {
      if (i % 3 !== 2)
        lens.material = (Math.floor(t * 2.35) + Math.floor(i / 12) + i) % 4 === 0 ? mist : glow;
    });
  };
  return root;
}
function contact() {
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 128;
  const c = canvas.getContext('2d'),
    g = c.createRadialGradient(64, 64, 0, 64, 64, 64);
  g.addColorStop(0, 'rgba(13,62,54,.54)');
  g.addColorStop(0.55, 'rgba(13,62,54,.22)');
  g.addColorStop(1, 'rgba(13,62,54,0)');
  c.fillStyle = g;
  c.fillRect(0, 0, 128, 128);
  return new T.CanvasTexture(canvas);
}
function shadow(p, w, d, y, texture, opacity) {
  const mesh = add(
    p,
    geo('shadow', () => new T.PlaneGeometry(1, 1)),
    0.08,
    y,
    0.08,
    new T.MeshBasicMaterial({ map: texture, transparent: true, opacity, depthWrite: false }),
  );
  mesh.scale.set(w, d, 1);
  mesh.rotation.x = -Math.PI * 0.5;
  mesh.castShadow = false;
  return mesh;
}
function pathBetween(a, b, p) {
  const c = a.clone().lerp(b, 0.5);
  c.y = -0.09;
  const curve = new T.CatmullRomCurve3([a, c, b]);
  const tube = (r, color) => add(p, new T.TubeGeometry(curve, 24, r, 8, false), 0, 0, 0, color);
  tube(0.065, '#548c86');
  tube(0.043, '#dafff6').position.y = 0.051;
  for (let i = 0; i < 6; i++) {
    const t = 0.37 + i * 0.052,
      collar = cylinder(p, 0, 0, 0, 0.081, 0.081, 0.048, i % 2 ? sea : cream, 10);
    collar.position.copy(curve.getPoint(t));
    collar.quaternion.setFromUnitVectors(new V(0, 1, 0), curve.getTangent(t));
  }
  return curve;
}

// Orthographic orbit. No pole singularity: the camera carries a continuous up
// vector through both poles, and pan always runs parallel to the screen.
export function createWorld({ canvas, point, hover, select, initial, onLoss, onOrbit }) {
  const renderer = new T.WebGLRenderer({
    canvas,
    alpha: true,
    antialias: true,
    powerPreference: 'low-power',
  });
  const gl = renderer.getContext(),
    ext = gl.getExtension('WEBGL_debug_renderer_info');
  const software =
    ext && /swiftshader|llvmpipe|software renderer/i.test(gl.getParameter(ext.UNMASKED_RENDERER_WEBGL));
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  const scene = new T.Scene(),
    camera = new T.OrthographicCamera(-9, 9, 6, -6, 0.05, 110);
  const texture = contact(),
    world = new T.Group(),
    groups = new Map();
  scene.add(world);
  renderer.setClearColor(0, 0);
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = T.PCFSoftShadowMap;
  renderer.shadowMap.autoUpdate = false;
  const key = new T.DirectionalLight('#fff0d6', 2.45);
  key.position.set(-5.3, 12, 6);
  key.castShadow = true;
  key.shadow.mapSize.setScalar(software ? 1024 : 2048);
  Object.assign(key.shadow.camera, { left: -12, right: 12, bottom: -12, top: 12, near: 0.2, far: 36 });
  key.shadow.normalBias = 0.018;
  key.shadow.bias = -0.0002;
  const sky = new T.HemisphereLight('#fffdf3', '#b7d9de', 1.72),
    rim = new T.DirectionalLight('#dafaff', 1.22);
  rim.position.set(1, 5, -6);
  scene.add(key, sky, rim);
  const stations = [],
    targets = [],
    physical = new Map(),
    paths = [],
    conduits = vector(world, 0, 0, 0);
  let width = 1,
    height = 1,
    selected = '',
    marked = '',
    finger = null,
    portrait = null,
    night = false;
  let blend = 0,
    anchors = {},
    suspended = false,
    paused = false,
    tour = false,
    dirty = true,
    lost = false,
    raf = 0;
  let yaw = heading,
    turn = heading,
    pitch = tilt,
    elevation = tilt,
    zoom = 1,
    level = 1;
  let map,
    network,
    room,
    flight,
    template,
    networkSignature = '',
    frustum = 18,
    offsetX = 0,
    offsetY = 0,
    last = 0,
    clock = 0,
    pointerTime = 0;
  const origin = new V(0, 0.61, 0),
    pivot = origin.clone(),
    goal = origin.clone();
  const ray = new T.Raycaster(),
    ndc = new T.Vector2(),
    temp = new V(),
    right = new V(),
    up = new V();
  const speed = new T.Vector2();
  const clamp = T.MathUtils.clamp;
  const step = (x) => {
    x = clamp(x, 0, 1);
    return x * x * (3 - 2 * x);
  };
  function dirtyFrame() {
    dirty = true;
    if (!raf && !suspended && !lost && !document.hidden) raf = requestAnimationFrame(tick);
  }
  const peerLines = vector(world, 0, 0, 0),
    peerDots = [];
  const materials = {
    tcp: new T.MeshBasicMaterial({ color: '#0092cc', toneMapped: false }),
    network: new T.MeshBasicMaterial({ color: '#d69135', toneMapped: false }),
    spark: light('#d8ffff'),
  };
  function addStation(node) {
    const { id, w, d, kind } = node;
    const rack = kind === 'fleet' ? createRacks(T, kit, 'box:' + (node.host?.id || '') + ':') : null;
    if (rack && !template) template = platform(w, d, 'fleet');
    const station = rack ? template.clone() : platform(w, d, kind);
    world.add(station);
    station.userData.id = id;
    const model =
      kind === 'eden'
        ? tower(T, kit)
        : kind === 'worker'
          ? workstation(T, kit)
          : kind === 'projects'
            ? repository(T, kit)
            : kind === 'evidence'
              ? archive()
              : rack.group;
    if (!rack) {
      bake(model);
      model.traverse((o) => {
        if (o.isMesh) {
          o.castShadow = !o.material.transparent;
          o.receiveShadow = true;
        }
      });
    } else {
      // The anodised stripe and the label share each server's identifying colour.
      for (const side of [-1, 1]) {
        box(station, side * 1.14, -0.28, d / 2 + 0.011, 0.53, 0.093, 0.037, node.color, 0.022);
        box(station, (side * w) / 2, -0.28, 0.6, 0.038, 0.091, 0.5, node.color, 0.022);
      }
    }
    model.position.y = 0.137;
    station.add(model);
    const pad = shadow(station, w * 0.9, d * 0.96, 0.133, texture, 0.75);
    pad.userData.decoration = true;
    const ambient = shadow(world, w * 1.52, d * 1.6, -1.62, texture, 0.51);
    const track = vector(station, 0, -0.413, 0);
    const trackMat = new T.MeshBasicMaterial({ color: '#75ffcf', transparent: true, opacity: 0.9 });
    box(track, 0, 0, 0, w - 0.045, 0.062, d - 0.045, trackMat, 0.03);
    track.traverse((o) => {
      o.userData.decoration = true;
    });
    let warning = null;
    if (rack) {
      const material = new T.MeshBasicMaterial({
        transparent: true,
        side: T.DoubleSide,
        depthWrite: false,
        toneMapped: false,
      });
      warning = add(
        station,
        geo('warning-ring', () => new T.RingGeometry(0.978, 1, 80)),
        0,
        -0.12,
        0,
        material,
      );
      warning.rotation.x = -Math.PI * 0.5;
      warning.visible = false;
      warning.raycast = () => {};
      warning.userData.decoration = true;
    }
    const item = {
      warning,
      station,
      model,
      ambient,
      id,
      w,
      d,
      rack,
      track,
      trackMat,
      pos: new V(),
      glide: 0,
      scale: 1,
      node,
      pad,
    };
    physical.set(id, item);
    groups.set(id, station);
    targets.push(station);
    stations.push(item);
  }
  function removeStation(s) {
    s.rack?.dispose();
    s.ambient.removeFromParent();
    s.ambient.material.dispose();
    s.pad.material.dispose();
    s.trackMat.dispose();
    s.warning?.material.dispose();
    s.station.removeFromParent();
    groups.delete(s.id);
    physical.delete(s.id);
    stations.splice(stations.indexOf(s), 1);
    targets.splice(targets.indexOf(s.station), 1);
  }
  function update(next) {
    const layoutChange = next.signature !== map?.signature;
    map = next;
    let dirtyFleet = false;
    for (const s of [...stations]) {
      const current = map.nodes.get(s.id);
      if (!current || current.color !== s.node.color) removeStation(s);
    }
    for (const node of map.nodes.values()) {
      if (!physical.has(node.id)) addStation(node);
      const s = physical.get(node.id);
      s.node = node;
      if (s.rack?.update(node.rows)) dirtyFleet = true;
    }
    canvas.dataset.racks = map.workloads.size;
    canvas.dataset.islands = map.hosts.length;
    if (layoutChange) {
      portrait = null;
      size();
    }
    if (layoutChange || dirtyFleet) {
      networkSignature = '';
      renderer.shadowMap.needsUpdate = true;
      if (selected.startsWith('box:') && map.workloads.has(selected)) focus(selected);
      dirtyFrame();
    }
  }
  function endpoint(id) {
    const s = physical.get(map.station(id)?.id);
    if (!s) return null;
    const p = s.pos.clone(),
      box = s.rack?.locate(id);
    if (box) {
      p.add(box.position);
      p.y += 0.24 + box.userData.height;
    } else if (s.rack) {
      // Anchor an aggregate route on the edge of its own deck.
      p.add(defaultView(1.69, 0.2, 0));
    } else p.y += 1.46;
    return p;
  }
  function threats(value) {
    for (const s of stations) {
      const signal = value.get(s.node.host?.id);
      const color = signal?.color;
      if (!s.warning || s.warningColor === color) continue;
      s.rack.alarm(signal);
      s.severity = signal?.level;
      s.warningColor = color;
      s.warning.visible = !!color;
      if (color) s.warning.material.color.set(color);
      dirtyFrame();
    }
  }
  function linkMap(value) {
    network = value;
    const edges = value?.routes(selected) || [];
    const key = JSON.stringify([edges, value?.observed, [...(value?.coverage || [])]]);
    if (key === networkSignature) return;
    networkSignature = key;
    for (const path of paths) {
      const state = value?.coverage.get(path.id);
      path.live = state === 'observed' || state === 'partial';
    }
    peerLines.traverse((o) => {
      if (o.geometry?.type === 'TubeGeometry') o.geometry.dispose();
    });
    peerLines.clear();
    peerDots.length = 0;
    for (const edge of edges) {
      const a = endpoint(edge.a),
        b = endpoint(edge.b);
      if (!a || !b) continue;
      const middle = a.clone().lerp(b, 0.5),
        span = a.distanceTo(b);
      middle.y = Math.max(a.y, b.y) + Math.min(4.5, 0.25 + span * 0.33);
      if (!map.workloads.has(edge.a) && !map.workloads.has(edge.b)) {
        const delta = b.clone().sub(a);
        // Keep bridges legible even when the islands line up with the camera.
        const lateral = new V(delta.z, 0, -delta.x).normalize();
        if (lateral.dot(defaultView(1, 0, 0)) < 0) lateral.negate();
        middle.addScaledVector(lateral, Math.min(3.1, span * 0.36));
        for (const pin of [a, b]) {
          const cap = ball(peerLines, pin.x, pin.y, pin.z, 0.093, materials.tcp);
          cap.castShadow = false;
        }
      }
      const curve = new T.QuadraticBezierCurve3(a, middle, b);
      const tube = add(
        peerLines,
        new T.TubeGeometry(curve, 32, clamp(span * 0.01, 0.009, 0.041), 6, false),
        0,
        0,
        0,
        materials[edge.kind],
      );
      tube.castShadow = false;
      tube.receiveShadow = false;
      if (edge.kind === 'tcp') {
        const spark = ball(peerLines, 0, 0, 0, clamp(0.015 * span, 0.026, 0.094), materials.spark);
        spark.castShadow = false;
        peerDots.push({ curve, spark });
      }
    }
    canvas.dataset.routes = edges.length;
    dirtyFrame();
  }
  // Sparse drifting motes give a sense of depth without simulating traffic.
  const particles = new T.BufferGeometry(),
    dust = new Float32Array(66 * 3);
  for (let i = 0; i < dust.length; i += 3) {
    dust[i] = random() * 19 - 9.5;
    dust[i + 1] = random() * 4 - 0.7;
    dust[i + 2] = random() * 18 - 9;
  }
  particles.setAttribute('position', new T.BufferAttribute(dust, 3));
  const motes = new T.Points(
    particles,
    new T.PointsMaterial({
      color: '#fffce5',
      size: 2.4,
      transparent: true,
      opacity: 0.78,
      depthWrite: false,
    }),
  );
  scene.add(motes);
  function size() {
    width = canvas.clientWidth;
    height = canvas.clientHeight;
    if (!width || !height || !map) return;
    const compact = width / height < 0.92;
    if (compact !== portrait) {
      portrait = compact;
      room = placement(map, compact);
      conduits.traverse((o) => {
        if (o.geometry?.type === 'TubeGeometry') o.geometry.dispose();
      });
      conduits.clear();
      paths.length = 0;
      for (const s of stations) {
        const { x, y, scale } = room.points.get(s.id);
        s.scale = scale;
        s.w = s.node.w * scale;
        s.d = s.node.d * scale;
        s.pos.copy(defaultView(x, s.node.y, y / Math.sin(tilt)));
        s.station.position.copy(s.pos);
        s.station.scale.setScalar(scale);
        s.ambient.position.x = s.pos.x + 0.17;
        s.ambient.position.z = s.pos.z + 0.11;
        if (s.id === 'eden') continue;
        const start = physical.get('eden').pos.clone();
        start.y -= 0.4;
        const end = s.pos.clone();
        end.y -= 0.43;
        const curve = pathBetween(start, end, conduits),
          pulse = ball(conduits, 0, 0, 0, 0.079, glow),
          tail = ball(conduits, 0, 0, 0, 0.045, glow);
        paths.push({ id: s.id, curve, pulse, tail, live: false });
      }
      const radius = Math.max(12, room.w * 0.73, room.h * 1.1);
      Object.assign(key.shadow.camera, {
        left: -radius,
        right: radius,
        top: radius,
        bottom: -radius,
        far: radius * 4,
      });
      key.position
        .set(-5.3, 12, 6)
        .normalize()
        .multiplyScalar(radius * 1.7);
      key.shadow.camera.updateProjectionMatrix();
      renderer.shadowMap.needsUpdate = true;
      networkSignature = '';
      if (network) linkMap(network);
    }
    frustum = Math.max(room.w, (room.h * width) / height);
    const dpi = Math.min(devicePixelRatio || 1, software ? 1 : 1.75, Math.sqrt(3300000 / (width * height)));
    renderer.setPixelRatio(dpi);
    renderer.setSize(width, height, false);
    if (selected) focus(selected);
    dirtyFrame();
  }
  function axis(a, b) {
    right.set(Math.cos(a), 0, -Math.sin(a));
    up.set(-Math.sin(a) * Math.sin(b), Math.cos(b), -Math.cos(a) * Math.sin(b));
  }
  function pose() {
    // When orbiting the overview, frame the whole projected archipelago.
    // Zoomed-in inspections keep a stable scale and orbit around the subject.
    let fit = frustum;
    if (zoom <= 1.05) {
      axis(yaw, pitch);
      let vertical = 0,
        horizontal = 0;
      for (const { pos, w, d, id } of stations) {
        const top = id === 'eden' ? 3.88 : 2.25;
        temp.copy(pos).sub(origin);
        const hPad = (Math.abs(right.x) * w + Math.abs(right.z) * d) / 2;
        horizontal = Math.max(horizontal, Math.abs(temp.dot(right)) + hPad);
        const y = temp.dot(up);
        vertical = Math.max(
          vertical,
          Math.abs(y - up.y) + 0.51 * (Math.abs(up.x) * w + Math.abs(up.z) * d),
          Math.abs(y + up.y * top) + 0.25 * (Math.abs(up.x) * w + Math.abs(up.z) * d),
        );
      }
      const frame = Math.max(
        frustum,
        horizontal * 2.19,
        (2 * vertical * width) / Math.max(height * 0.65, height - (portrait ? 244 : 165)),
      );
      fit = T.MathUtils.lerp(frustum, frame, step((1.05 - zoom) / 0.05));
    }
    const a = blend > 0 ? yaw + Math.atan2(Math.sin(heading - yaw), Math.cos(heading - yaw)) * blend : yaw;
    const b =
      blend > 0
        ? pitch + Math.atan2(Math.sin(Math.PI / 2 - pitch), Math.cos(Math.PI / 2 - pitch)) * blend
        : pitch;
    const n = T.MathUtils.lerp(fit / (2 * zoom), frustum / 2, blend),
      v = (n * height) / width;
    const ox = ((offsetX * 2 * n) / width) * (1 - blend),
      oy = ((offsetY * 2 * v) / height) * (1 - blend);
    Object.assign(camera, { left: -n + ox, right: n + ox, top: v - oy, bottom: -v - oy });
    axis(a, b);
    camera.up.copy(up);
    const center = temp.copy(pivot).lerp(origin, blend);
    camera.position
      .set(Math.sin(a) * Math.cos(b), Math.sin(b), Math.cos(a) * Math.cos(b))
      .multiplyScalar(36)
      .add(center);
    camera.lookAt(center);
    camera.updateProjectionMatrix();
    camera.updateMatrixWorld();
    canvas.dataset.yaw = ((yaw * 180) / Math.PI).toFixed(2);
    canvas.dataset.pitch = ((pitch * 180) / Math.PI).toFixed(2);
    canvas.dataset.zoom = zoom.toFixed(3);
    const points = [];
    for (const s of stations) {
      const { id, station, pos, w, d, glide } = s;
      station.position.copy(pos);
      station.position.y += glide * 0.105;
      const anchor = anchors[id];
      if (blend && anchor) {
        // Move each compressed physical node into its matching vector symbol.
        temp.set((2 * anchor.x) / width - 1, 1 - (2 * anchor.y) / height, 0).unproject(camera);
        const normal = new V().setFromMatrixColumn(camera.matrixWorld, 2);
        temp.addScaledVector(normal, -normal.dot(new V().subVectors(temp, pos)));
        const t = step(blend);
        station.position.lerp(temp, t);
        const scale = T.MathUtils.lerp(1, clamp((anchor.width * frustum) / (width * w), 0.22, 2), t);
        station.scale.set(scale, Math.max(0.018, 1 - t), scale).multiplyScalar(s.scale);
      } else station.scale.setScalar(s.scale);
      const depth = pos.x * Math.sin(a) + pos.z * Math.cos(a);
      temp.copy(station.position).project(camera);
      const px = width / (2 * n),
        x = (temp.x + 1) * width * 0.5,
        cy = (1 - temp.y) * height * 0.5;
      const projection = 0.5 * (Math.abs(up.x) * w + Math.abs(up.z) * d);
      const height3D = id === 'eden' ? 3.78 : s.rack ? 1.65 : 2.12;
      // Crossing either pole flips which silhouette edge contains the roof.
      const extents = Math.max(projection + Math.max(0, up.y) * 0.87, projection * 0.68 - up.y * height3D);
      const behind = depth * Math.sin(b) < -0.7 && up.y > 0;
      const top = Math.max(projection * 0.68 + up.y * height3D, projection + Math.max(0, -up.y) * 0.88);
      const above = cy - top * px - (portrait ? 26 : 36),
        below = cy + extents * px + 6;
      points.push({ id, x, cy, above, below, behind, depth });
    }
    // Account for chrome, labels and adjacent station centers after rotation.
    const placed = [];
    for (const p of points.sort((a, b) => a.depth - b.depth)) {
      const choices = p.behind ? [p.above, p.below] : [p.below, p.above];
      const bottom = width <= 640 ? 153 : Math.abs(p.x - width / 2) < 207 ? 128 : 83;
      let x = p.x;
      let y = choices.find(
        (y) =>
          y > (width < 640 ? 88 : 69) &&
          y < height - bottom &&
          !(p.x > width - 138 && y > height - 292 && width > 640) &&
          !(p.x < 205 && y > height - 126 && width > 640) &&
          !placed.some((q) => Math.abs(p.x - q.x) < (portrait ? 95 : 128) && Math.abs(y - q.y) < 33) &&
          !points.some(
            (q) =>
              q.id !== p.id &&
              Math.abs(p.x - q.x) < (portrait ? 55 : 96) &&
              y > q.above + 7 &&
              y < q.below - 3,
          ),
      );
      if (
        y == null &&
        width > 850 &&
        map.hosts.length > 1 &&
        map.hosts.length <= 6 &&
        !selected &&
        zoom <= 1.05
      ) {
        const edge = p.x < width * 0.5 ? -1 : 1;
        const slotX = p.x + edge * ((width / (2 * n)) * 2.5 + 62);
        const slotY = p.cy - 29;
        if (
          slotX > 76 &&
          slotX < width - 122 &&
          slotY > 85 &&
          slotY < height - 128 &&
          !placed.some((q) => Math.abs(slotX - q.x) < 145 && Math.abs(slotY - q.y) < 37) &&
          !points.some(
            (q) => q.id !== p.id && Math.abs(slotX - q.x) < 160 && slotY > q.above && slotY < q.below,
          )
        ) {
          x = slotX;
          y = slotY;
        }
      }
      if (y != null) placed.push({ x, y });
      point(p.id, x, y ?? choices[0], zoom, y == null);
    }
  }
  function bound() {
    const span = Math.max(room.w, room.h) * 1.25;
    goal.clampScalar(-span, span);
  }
  function stopSpin() {
    speed.set(0, 0);
    if (tour) {
      tour = false;
      onOrbit?.(false);
    }
  }
  function wheel(factor, x = width * 0.5, y = height * 0.5) {
    interrupt();
    const old = level;
    level = clamp(old * factor, 0.48, Math.max(10, frustum / 1.48));
    const k = (frustum / width) * (1 / old - 1 / level);
    axis(turn, elevation);
    goal
      .addScaledVector(right, (x - width * 0.5 + offsetX) * k)
      .addScaledVector(up, (height * 0.5 - offsetY - y) * k);
    bound();
    dirtyFrame();
  }
  function pan(dx, dy) {
    interrupt();
    const k = frustum / (width * level);
    axis(turn, elevation);
    goal.addScaledVector(right, -dx * k).addScaledVector(up, dy * k);
    bound();
    dirtyFrame();
  }
  function orbit(dx, dy = 0, inertial = false) {
    turn += dx;
    elevation += dy;
    if (inertial) {
      const now = performance.now(),
        dt = Math.max(10, now - pointerTime);
      speed.set(clamp((dx * 1000) / dt, -3.3, 3.3), clamp((dy * 1000) / dt, -2.7, 2.7));
      pointerTime = now;
    }
    dirtyFrame();
  }
  function interrupt() {
    if (!flight) return;
    flight = null;
    level = zoom;
    goal.copy(pivot);
  }
  function travel() {
    const distance = pivot.distanceTo(goal);
    if (suspended || motion.matches || paused || software || distance < 0.15) {
      flight = null;
      return;
    }
    // Pull back between distant setups. Interpolate scale logarithmically so
    // short movements and long cross-map flights both finish at the object.
    const via = Math.min(zoom, level, frustum / Math.max(1, distance * 1.45));
    flight = {
      from: pivot.clone(),
      start: performance.now(),
      duration: clamp(345 + distance * 14, 365, 635),
      level: zoom,
      via,
    };
  }
  function focus(id) {
    const station = physical.get(map.station(id)?.id);
    if (!station) return;
    const obj = station.rack?.locate(id);
    selected = id;
    stopSpin();
    goal.copy(station.pos);
    if (obj) {
      goal.add(obj.position);
      goal.y += 0.29 + obj.userData.height * 0.54;
    } else goal.y += id === 'eden' ? 1.14 : 0.48;
    const mobile = width <= 640;
    const roomW = mobile ? width * 0.92 : width - Math.min(width * 0.41, 355);
    const span = obj ? Math.max(1.38, obj.userData.width * 5.7) : 6.7 * station.scale;
    const fit = Math.min(roomW / span, height / (obj ? span * (mobile ? 2.45 : 1.08) : mobile ? 10 : 7.8));
    level = clamp((fit * frustum) / width, 1.08, Math.max(9, frustum / 1.52));
    travel();
    linkMap(network);
    dirtyFrame();
  }
  function unpin() {
    selected = marked = '';
    goal.copy(origin);
    level = 1;
    travel();
    linkMap(network);
    dirtyFrame();
  }
  function reset() {
    stopSpin();
    unpin();
    turn = heading + TAU * Math.round((yaw - heading) / TAU);
    elevation = tilt + TAU * Math.round((pitch - tilt) / TAU);
    dirtyFrame();
  }
  function mark(id) {
    if (marked === id) return;
    marked = id;
    dirtyFrame();
  }
  function pick(e) {
    ndc.set((2 * e.clientX) / width - 1, 1 - (2 * e.clientY) / height);
    ray.setFromCamera(ndc, camera);
    for (const hit of ray.intersectObjects(targets, true)) {
      if (hit.object.userData.decoration) continue;
      let obj = hit.object;
      while (obj && !obj.userData.id) obj = obj.parent;
      if (obj?.userData.id) return obj.userData.id;
    }
    return '';
  }
  let dragging = false;
  const cancel = gestures(canvas, {
    orbit,
    pan,
    zoom: wheel,
    start() {
      interrupt();
      dragging = true;
      stopSpin();
      pointerTime = performance.now();
    },
    end(cancelled) {
      dragging = false;
      if (cancelled || performance.now() - pointerTime > 90) speed.set(0, 0);
      dirtyFrame();
    },
    hover(e) {
      finger = e;
      if (!e) {
        mark('');
        hover('');
      }
      dirtyFrame();
    },
    tap: (e) => select(pick(e)),
    reset: (e) => {
      if (!pick(e)) reset();
    },
  });
  function theme(dark) {
    night = dark;
    key.intensity = dark ? 1.26 : 2.09;
    rim.intensity = dark ? 1.82 : 1.04;
    sky.intensity = dark ? 0.87 : 1.72;
    sky.color.set(dark ? '#98c9fa' : '#fffcf5');
    rim.color.set(dark ? '#48efd3' : '#d0f8ff');
    dirtyFrame();
  }
  function tick(now) {
    raf = 0;
    if (suspended || lost || document.hidden || !width || !height) return;
    // The full-screen tool owns interaction. Keep the last frame behind its backdrop.
    // The body observer schedules a fresh frame when the tool closes.
    if (document.body.classList.contains('tool-open')) return;
    const animate = !motion.matches && !paused;
    const instant = motion.matches || paused || software;
    const delta = last ? Math.min(0.09, (now - last) / 1000) : 0.025;
    const inertial = !dragging && speed.lengthSq() > 0.003 && animate && !software;
    if (!dirty && !inertial && !finger && !tour && (!animate || software)) return;
    if (!dirty && !finger && !tour && !inertial && now - last < 32) {
      raf = requestAnimationFrame(tick);
      return;
    }
    if (finger) {
      const id = pick(finger);
      canvas.style.cursor = id ? 'pointer' : 'grab';
      hover(id, finger.clientX, finger.clientY);
      mark(id);
      finger = null;
    }
    if (animate) clock += delta;
    if (inertial) {
      turn += speed.x * delta;
      elevation += speed.y * delta;
      speed.multiplyScalar(Math.exp(-7.8 * delta));
    }
    if (tour) turn += delta * 0.16;
    last = now;
    const alpha = instant ? 1 : 1 - Math.exp(-(dragging ? 36 : 14) * delta);
    const mobile = width <= 640;
    const dx = selected && !mobile ? Math.min(width * 0.185, 173) : 0,
      dy = selected && mobile ? height * 0.16 : 0;
    offsetX += (dx - offsetX) * alpha;
    offsetY += (dy - offsetY) * alpha;
    if (flight && !instant) {
      const t = step((now - flight.start) / flight.duration);
      const m = 1 - t;
      pivot.lerpVectors(flight.from, goal, t);
      zoom = Math.exp(
        m * m * Math.log(flight.level) + 2 * m * t * Math.log(flight.via) + t * t * Math.log(level),
      );
      if (t >= 1) flight = null;
    } else {
      flight = null;
      zoom += (level - zoom) * alpha;
      pivot.lerp(goal, alpha);
    }
    yaw += (turn - yaw) * alpha;
    pitch += (elevation - pitch) * alpha;
    let moving =
      !!flight ||
      Math.abs(level - zoom) > 0.0005 ||
      Math.abs(turn - yaw) > 0.0002 ||
      Math.abs(elevation - pitch) > 0.0002 ||
      pivot.distanceTo(goal) > 0.001 ||
      Math.abs(offsetX - dx) > 0.12 ||
      Math.abs(offsetY - dy) > 0.12;
    const active = marked || selected,
      owner = map.station(active);
    for (const s of stations) {
      const hovered = owner?.id === s.id;
      s.glide += ((hovered ? 1 : 0) - s.glide) * alpha;
      if (Math.abs(s.glide - (hovered ? 1 : 0)) > 0.002) moving = true;
      s.track.visible = !!s.warningColor || s.glide > 0.01;
      s.trackMat.opacity = s.warningColor ? 1 : 0.85 * s.glide;
      s.trackMat.color.set(s.warningColor || (night ? '#92ffe1' : '#39e0ac'));
      if (s.warningColor) {
        const beat = animate && !software && s.severity !== 'watch' ? (clock * 0.51) % 1 : 0.35;
        const scale = 0.62 + beat * 0.11;
        s.warning.scale.set(s.w * scale, s.d * scale, 1);
        s.warning.material.opacity = 0.85 * (1 - beat);
      }
      s.model.userData.tick?.(clock, s.glide);
      s.ambient.visible = blend < 0.12 && Math.cos(pitch) > 0.25;
    }
    for (const s of stations)
      if (s.rack?.tick(clock, active, instant ? 1 : delta, !instant)) moving = true;
    peerLines.visible = blend < 0.32;
    peerDots.forEach(({ curve, spark }, i) =>
      spark.position.copy(curve.getPoint(0.5 + 0.5 * Math.cos(clock * 1.8 + i))),
    );
    paths.forEach(({ curve, pulse, tail, live }, i) => {
      pulse.visible = tail.visible = live;
      if (!live) return;
      const progress = (clock * 0.155 + i * 0.223) % 1;
      pulse.position.copy(curve.getPoint(progress));
      pulse.position.y += 0.087;
      tail.position.copy(curve.getPoint((progress + 0.981) % 1));
      tail.position.y += 0.087;
    });
    conduits.visible = blend < 0.3;
    motes.visible = !software && animate && blend < 0.1;
    motes.rotation.y = 0.018 * clock;
    motes.position.y = Math.sin(clock * 0.38) * 0.17;
    if (dirty || moving || tour || inertial) pose();
    renderer.render(scene, camera);
    // Resource counts are available even where the driver hides allocated bytes.
    const { geometries, textures } = renderer.info.memory;
    if (Number(canvas.dataset.geometries) !== geometries) canvas.dataset.geometries = geometries;
    if (Number(canvas.dataset.textures) !== textures) canvas.dataset.textures = textures;
    dirty = moving;
    if (!raf && (moving || inertial || (tour || (animate && !software))))
      raf = requestAnimationFrame(tick);
  }
  function flatten(amount, positions) {
    blend = amount;
    anchors = positions;
    if (amount > 0) {
      stopSpin();
      finger = null;
      marked = '';
    }
    suspended = amount === 1;
    if (suspended) {
      flight = null;
      zoom = level;
      pivot.copy(goal);
    }
    if (!suspended) dirtyFrame();
  }
  function pause(value) {
    paused = value;
    if (value) stopSpin();
    dirtyFrame();
  }
  function cruise() {
    if (motion.matches || paused) {
      orbit(Math.PI / 4);
      return;
    }
    tour = !tour;
    onOrbit?.(tour);
    dirtyFrame();
  }
  canvas.addEventListener('webglcontextlost', (event) => {
    event.preventDefault();
    lost = true;
    onLoss?.();
  });
  document.addEventListener('visibilitychange', dirtyFrame);
  new MutationObserver(dirtyFrame).observe(document.body, { attributes: true, attributeFilter: ['class'] });
  motion.addEventListener('change', () => {
    if (motion.matches) stopSpin();
    dirtyFrame();
  });
  new ResizeObserver(size).observe(canvas);
  update(initial);
  theme(document.documentElement.dataset.theme === 'dark');
  pose();
  dirtyFrame();
  return {
    focus,
    threats,
    reset,
    theme,
    mark,
    update,
    linkMap,
    rotate: orbit,
    pan,
    cruise,
    unpin,
    zoom: wheel,
    flatten,
    pause,
    cancel,
    software,
  };
}
