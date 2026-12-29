/** Observed host components. +Z is the front and the floor is y=0. */
import { beaconGeometry, beaconMaterial } from './beacons.js';

// Bound to the rendering kit. Three detail tiers and three beacon shapes
// cover every island and are independent of inventory and server identity.
const libraries = new WeakMap();
export function createRacks(T, kit, prefix = 'box:') {
  if (!libraries.has(kit)) libraries.set(kit, new Map());
  const library = libraries.get(kit);
  function shared(name, make) {
    if (!library.has(name)) library.set(name, make());
    return library.get(name);
  }
  const { box: kitBox, ball, cylinder, mat } = kit;
  const group = new T.Group();
  group.name = 'Observed workloads';
  const targets = [];
  const lookup = new Map();
  const C = {
    porcelain: '#e8ecdc',
    ivory: '#fff9e6',
    stone: '#b2c7b5',
    dark: '#243f3b',
    inset: '#14332f',
    edge: '#567c6c',
    vent: '#86a692',
    brass: '#c4a878',
    gold: '#e4cb98',
    green: '#68a78d',
  };
  const paint = new T.MeshStandardMaterial({
    color: '#ffffff',
    vertexColors: true,
    roughness: 0.64,
    metalness: 0.12,
  });
  const lamp = new T.MeshBasicMaterial({ color: '#ffffff', toneMapped: false });
  // Invisible materials stay raycastable without adding a rendered draw call.
  const hitMaterial = new T.MeshBasicMaterial({ visible: false, side: T.DoubleSide });
  const hitGeometry = new T.BoxGeometry(0.81, 1, 0.84);
  const haloMaterial = new T.MeshBasicMaterial({
    color: '#63cfb0',
    transparent: true,
    opacity: 0.7,
    depthWrite: false,
    side: T.DoubleSide,
  });
  const haloGeometry = new T.RingGeometry(0.373, 0.395, 44);
  const halo = new T.Mesh(haloGeometry, haloMaterial);
  halo.name = 'Selected component · contact ring';
  halo.rotation.x = -Math.PI / 2;
  halo.visible = false;
  halo.userData.decoration = true;
  halo.raycast = () => {};
  group.add(halo);
  // A small cut stone marks the selected roof even when its base is occluded.
  const marker = new T.Mesh(new T.OctahedronGeometry(1), mat('#ffd169'));
  marker.raycast = () => {};
  marker.visible = false;
  group.add(marker);
  const dummy = new T.Object3D(),
    color = new T.Color(),
    inverse = new T.Matrix4();
  const point = new T.Vector3(),
    normal = new T.Vector3();
  const bodyTint = ['#fff8e6', '#e3efdb', '#dcebe5', '#e2eaf0', '#f4e7ca', '#e9e9d8'];
  let signature = null,
    entries = [],
    allocations = [],
    batches = null,
    mode = 'empty',
    empty = null;
  let selected = '',
    disposed = false,
    lastTime = 0;
  const fixtures = new Map();
  let signal = null,
    lenses = null,
    rotorDirty = false;

  function box(p, x, y, z, w, h, d, c, r = 0) {
    return kitBox(p, x, y, z, w, h, d, c, mode === 'large' ? 0 : r);
  }

  function hash(value) {
    let result = 2166136261;
    for (const char of String(value)) result = Math.imul(result ^ char.charCodeAt(0), 16777619);
    return result >>> 0;
  }
  function state(row) {
    const health = String(row.health || '').toLowerCase(),
      status = String(row.status || '').toLowerCase();
    if (/paused|disabled|suspended/.test(health + ' ' + status))
      return { id: 'paused', color: '#98aca8', pulse: 0, speed: 0 };
    if (
      /unhealthy|failed|failure|dead|error|crash|offline|exited|inactive|not.running|stopped/.test(
        health + ' ' + status,
      )
    )
      return { id: 'failed', color: '#e99a7c', pulse: 0.12, speed: 0 };
    if (/starting|pending|degraded|warning|restarting|initializ|activating/.test(health + ' ' + status))
      return { id: 'pending', color: '#e7bd77', pulse: 0.1, speed: 0.38 };
    if (
      /^(healthy|ok|running|active|up)$/.test(health) ||
      (!health && /^(running|active|up)(\b|\s|$)/.test(status))
    )
      return { id: 'healthy', color: '#8adebd', pulse: 0.045, speed: 1.1 };
    return { id: 'unknown', color: '#a3bcc4', pulse: 0.035, speed: 0 };
  }
  function own(geometry) {
    allocations.push(geometry);
    return geometry;
  }
  function mesh(parent, geometry, material, x = 0, y = 0, z = 0) {
    const item = new T.Mesh(geometry, material);
    item.position.set(x, y, z);
    parent.add(item);
    return item;
  }
  function torus(parent, x, y, z, radius, tube, tint, axis = 'y', segments = 32, arc = Math.PI * 2) {
    const item = mesh(parent, new T.TorusGeometry(radius, tube, 5, segments, arc), mat(tint), x, y, z);
    item.userData.temporaryGeometry = true;
    if (axis === 'y') item.rotation.x = Math.PI / 2;
    else if (axis === 'x') item.rotation.y = Math.PI / 2;
    return item;
  }
  // Keep the kit's cached primitives, and own only the resulting baked geometry.
  function merge(root, reusable = false) {
    root.updateWorldMatrix(true, true);
    inverse.copy(root.matrixWorld).invert();
    const positions = [],
      normals = [],
      colors = [],
      indices = [];
    const matrix = new T.Matrix4(),
      normalMatrix = new T.Matrix3();
    let offset = 0;
    root.traverse((item) => {
      if (!item.isMesh) return;
      const geometry = item.geometry,
        a = geometry.attributes.position,
        b = geometry.attributes.normal;
      if (!a || !b) return;
      matrix.multiplyMatrices(inverse, item.matrixWorld);
      normalMatrix.getNormalMatrix(matrix);
      const tint = item.material.color || new T.Color('#ffffff');
      for (let i = 0; i < a.count; i++) {
        point.fromBufferAttribute(a, i).applyMatrix4(matrix);
        normal.fromBufferAttribute(b, i).applyNormalMatrix(normalMatrix);
        positions.push(point.x, point.y, point.z);
        normals.push(normal.x, normal.y, normal.z);
        colors.push(tint.r, tint.g, tint.b);
      }
      if (geometry.index) for (const i of geometry.index.array) indices.push(offset + i);
      else for (let i = 0; i < a.count; i++) indices.push(offset + i);
      offset += a.count;
      if (item.userData.temporaryGeometry) geometry.dispose();
    });
    const geometry = new T.BufferGeometry();
    if (!reusable) own(geometry);
    geometry.setAttribute('position', new T.Float32BufferAttribute(positions, 3));
    geometry.setAttribute('normal', new T.Float32BufferAttribute(normals, 3));
    geometry.setAttribute('color', new T.Float32BufferAttribute(colors, 3));
    geometry.setIndex(indices);
    geometry.computeBoundingBox();
    geometry.computeBoundingSphere();
    return geometry;
  }
  function feet(parent) {
    for (const x of [-0.235, 0.235])
      for (const z of [-0.255, 0.255]) {
        box(parent, x, 0.026, z, 0.11, 0.052, 0.13, C.dark, 0.014);
        box(parent, x, 0.056, z, 0.075, 0.023, 0.087, C.brass, 0.007);
      }
    box(parent, 0, 0.089, 0, 0.69, 0.058, 0.72, C.edge, 0.022);
    box(parent, 0, 0.12, 0, 0.66, 0.026, 0.69, C.porcelain, 0.012);
  }
  function container(detail) {
    const root = new T.Group(),
      lights = new T.Group();
    const detailed = detail === 'small',
      simple = detail === 'large';
    feet(root);
    // Open front frame, inset trays and a continuous rear spine.
    box(root, 0, 0.553, -0.263, 0.595, 0.835, 0.11, C.dark, 0.022);
    for (const x of [-0.305, 0.305]) {
      box(root, x, 0.548, 0.015, 0.051, 0.84, 0.635, C.porcelain, 0.021);
      box(root, x * 0.91, 0.544, 0.331, 0.026, 0.76, 0.027, C.gold, 0.006);
    }
    box(root, 0, 0.535, 0.266, 0.52, 0.759, 0.047, C.inset, 0.016);
    box(root, 0, 0.99, 0, 0.69, 0.078, 0.715, C.ivory, 0.027);
    box(root, 0, 1.03, -0.015, 0.565, 0.016, 0.57, C.stone, 0.007);
    const count = simple ? 3 : detailed ? 5 : 4;
    for (let i = 0; i < count; i++) {
      const y = 0.23 + i * (0.61 / (count - 1));
      box(root, 0, y, 0.315, 0.493, simple ? 0.124 : 0.102, 0.093, C.stone, 0.015);
      box(root, -0.044, y, 0.366, 0.298, 0.046, 0.016, C.dark, 0.004);
      box(root, 0.158, y, 0.377, 0.103, 0.017, 0.024, C.brass, 0.005);
      box(lights, -0.205, y + 0.012, 0.378, 0.031, 0.024, 0.012, '#ffffff', 0.004);
      if (detailed)
        for (let j = 0; j < 5; j++)
          box(root, -0.15 + j * 0.045, y, 0.377, 0.012, 0.029, 0.008, C.vent, 0.002);
    }
    for (let i = 0; i < (simple ? 3 : 6); i++)
      box(
        root,
        -0.16 + i * (simple ? 0.16 : 0.064),
        1.041,
        -0.025,
        simple ? 0.047 : 0.032,
        0.01,
        0.322,
        C.edge,
        0.003,
      );
    for (const z of [-0.24, 0.24]) {
      if (!simple) for (const x of [-0.271, 0.271]) ball(root, x, 1.039, z, 0.01, C.brass);
      box(root, 0, 0.955, z > 0 ? 0.362 : -0.341, 0.235, 0.029, 0.016, C.brass, 0.006);
    }
    // The camera-facing side has a real recessed fan enclosure.
    box(root, 0.338, 0.539, -0.01, 0.019, 0.585, 0.484, C.stone, 0.013);
    box(root, 0.351, 0.539, -0.01, 0.012, 0.524, 0.428, C.dark, 0.01);
    const fan = cylinder(root, 0.366, 0.572, -0.079, 0.137, 0.137, 0.017, C.inset, simple ? 12 : 28);
    fan.rotation.z = Math.PI / 2;
    torus(root, 0.378, 0.572, -0.079, 0.124, 0.009, C.brass, 'x', simple ? 16 : 32);
    for (let i = 0; i < (simple ? 3 : 5); i++) {
      box(root, 0.365, 0.313 + i * 0.041, 0.063, 0.011, 0.013, 0.193, C.vent, 0.003);
      box(root, -0.338, 0.342 + i * 0.075, -0.015, 0.014, 0.022, 0.361, C.edge, 0.004);
    }
    // Rear power inlet, network sockets and strain-relieved wiring.
    box(root, 0, 0.533, -0.328, 0.511, 0.705, 0.025, C.stone, 0.015);
    for (let i = 0; i < (simple ? 2 : 4); i++) {
      box(root, -0.118, 0.373 + i * 0.097, -0.35, 0.154, 0.043, 0.027, C.dark, 0.005);
      box(root, -0.118, 0.373 + i * 0.097, -0.367, 0.098, 0.017, 0.013, C.brass, 0.003);
    }
    box(root, 0.155, 0.266, -0.354, 0.115, 0.101, 0.039, C.dark, 0.012);
    box(root, 0.155, 0.266, -0.379, 0.055, 0.043, 0.012, C.inset, 0.003);
    box(lights, 0.155, 0.405, -0.353, 0.052, 0.022, 0.017, '#ffffff', 0.005);
    if (detailed) {
      const curve = new T.CatmullRomCurve3([
        new T.Vector3(-0.12, 0.35, -0.375),
        new T.Vector3(-0.17, 0.23, -0.387),
        new T.Vector3(-0.15, 0.151, -0.37),
        new T.Vector3(0.08, 0.15, -0.355),
      ]);
      const cable = mesh(root, new T.TubeGeometry(curve, 14, 0.009, 5, false), mat(C.green));
      cable.userData.temporaryGeometry = true;
      for (const x of [-0.222, 0.222])
        for (const y of [0.205, 0.858]) ball(root, x, y, -0.348, 0.009, C.brass);
    }
    ball(lights, -0.245, 1.054, 0.239, simple ? 0.026 : 0.032, '#ffffff');
    return { body: merge(root, true), lights: merge(lights, true) };
  }
  function service(detail) {
    const root = new T.Group(),
      lights = new T.Group();
    const simple = detail === 'large',
      detailed = detail === 'small',
      segments = simple ? 12 : 28;
    feet(root);
    // Standalone system services are compact relay appliances, never rack cabinets.
    cylinder(root, 0, 0.192, 0, 0.281, 0.294, 0.113, C.stone, segments);
    cylinder(root, 0, 0.467, 0, 0.246, 0.257, 0.49, C.porcelain, segments);
    cylinder(root, 0, 0.729, 0, 0.278, 0.247, 0.063, C.edge, segments);
    cylinder(root, 0, 0.776, 0, 0.281, 0.281, 0.043, C.ivory, segments);
    torus(root, 0, 0.755, 0, 0.272, 0.009, C.brass, 'y', segments);
    box(root, 0, 0.471, 0.244, 0.407, 0.292, 0.051, C.dark, 0.027);
    const bezel = cylinder(root, 0, 0.474, 0.284, 0.108, 0.108, 0.025, C.brass, segments);
    bezel.rotation.x = Math.PI / 2;
    const inset = cylinder(root, 0, 0.474, 0.301, 0.087, 0.087, 0.015, C.inset, segments);
    inset.rotation.x = Math.PI / 2;
    const lens = cylinder(lights, 0, 0.474, 0.313, 0.059, 0.059, 0.008, '#ffffff', simple ? 12 : 24);
    lens.rotation.x = Math.PI / 2;
    box(root, 0, 0.655, 0.264, 0.207, 0.03, 0.014, C.gold, 0.006);
    cylinder(lights, 0, 0.804, 0, 0.075, 0.075, 0.013, '#ffffff', segments);
    for (const side of [-1, 1]) {
      box(root, side * 0.213, 0.472, 0, 0.053, 0.312, 0.138, C.edge, 0.015);
      for (let i = 0; i < (simple ? 2 : 4); i++)
        box(root, side * 0.247, 0.37 + i * 0.061, 0, 0.016, 0.017, 0.105, C.vent, 0.004);
      box(root, side * 0.111, 0.36, -0.252, 0.091, 0.061, 0.041, C.dark, 0.009);
      box(root, side * 0.111, 0.36, -0.276, 0.052, 0.018, 0.013, C.brass, 0.003);
    }
    for (let i = 0; i < (simple ? 3 : 6); i++) {
      const angle = Math.PI * (0.2 + i * 0.12);
      const x = Math.cos(angle) * 0.17,
        z = -0.04 - Math.sin(angle) * 0.13;
      const vent = box(root, x, 0.802, z, 0.018, 0.008, detailed ? 0.098 : 0.067, C.edge, 0.003);
      vent.rotation.y = (i - 2.5) * 0.17;
    }
    box(lights, 0, 0.593, -0.251, 0.07, 0.018, 0.014, '#ffffff', 0.004);
    if (detailed) {
      torus(root, 0, 0.249, 0, 0.265, 0.007, C.brass, 'y', 32);
      for (const x of [-0.29, 0.29]) for (const z of [-0.26, 0.26]) ball(root, x, 0.142, z, 0.011, C.brass);
    }
    return { body: merge(root, true), lights: merge(lights, true) };
  }
  function rotor() {
    const root = new T.Group();
    const hub = cylinder(root, 0, 0, 0, 0.025, 0.025, 0.018, C.brass, 12);
    hub.rotation.z = Math.PI / 2;
    for (let i = 0; i < 5; i++) {
      const vane = new T.Group();
      vane.rotation.x = i * Math.PI * 0.4;
      box(vane, 0, 0.058, 0.018, 0.012, 0.086, 0.038, i % 2 ? C.vent : C.edge, 0.009);
      root.add(vane);
    }
    return merge(root, true);
  }
  function batch(geometry, material, count, name) {
    const item = new T.InstancedMesh(geometry, material, count);
    item.name = name;
    item.castShadow = material === paint;
    item.receiveShadow = material === paint;
    item.instanceMatrix.setUsage(T.DynamicDrawUsage);
    // Enclose the entire packed deck, including the selection lift. Three can
    // now discard off-camera islands without recomputing bounds each frame.
    item.boundingSphere = new T.Sphere(new T.Vector3(0, 0.77, 0), 2.45);
    item.raycast = () => {};
    group.add(item);
    return item;
  }
  function alarm(next) {
    signal = next;
    const strength = { watch: 1, high: 2, critical: 3 }[signal?.level] || 0;
    if (!strength) {
      for (const fixture of fixtures.values()) fixture.visible = false;
      return;
    }
    lenses ??= beaconMaterial(T);
    lenses.uniforms.tint.value.set(signal.color);
    lenses.uniforms.severity.value = strength;
    for (const kind of empty ? ['hub'] : ['container', 'service']) {
      const body = batches?.[kind].body;
      const count = body ? body.count : 1;
      let fixture = fixtures.get(kind);
      if (!fixture && count) {
        const shape = shared('light-' + kind, () => beaconGeometry(T, kind));
        fixture = batch(shape, lenses, 1, kind + ' · host warning');
        // The shared transform buffer follows selection and layout without
        // uploading another per-model matrix. Both meshes retire together.
        if (body) fixture.instanceMatrix = body.instanceMatrix;
        fixture.userData.decoration = true;
        fixtures.set(kind, fixture);
      }
      if (fixture) {
        fixture.count = count;
        fixture.visible = count > 0;
      }
    }
  }
  function pack(count) {
    const gap = Math.max(0.018, Math.min(0.09, 0.25 / Math.sqrt(count)));
    let best = null;
    for (let columns = 1; columns <= count; columns++) {
      const rows = Math.ceil(count / columns);
      const scale = Math.min(
        1.13,
        (3 - gap * (columns - 1)) / (0.82 * columns),
        (2.32 - gap * (rows - 1)) / (0.86 * rows),
      );
      const score = scale - (columns * rows - count) * 0.0004 - Math.abs(columns / rows - 1.35) * 0.00001;
      if (!best || score > best.score) best = { columns, rows, scale, gap, score };
    }
    return best;
  }
  function retire() {
    group.children.slice().forEach((child) => {
      if (child === halo || child === marker) return;
      if (child.isInstancedMesh) child.dispose();
      group.remove(child);
    });
    allocations.forEach((geometry) => geometry.dispose());
    allocations = [];
    fixtures.clear();
    targets.length = 0;
    lookup.clear();
    entries = [];
    batches = null;
    empty = null;
  }
  function connectingHub() {
    const root = new T.Group(),
      signal = new T.Group();
    cylinder(root, 0, 0.04, 0, 0.665, 0.715, 0.08, C.edge, 48);
    cylinder(root, 0, 0.094, 0, 0.624, 0.657, 0.032, C.porcelain, 48);
    torus(root, 0, 0.116, 0, 0.574, 0.012, C.brass, 'y', 48);
    cylinder(root, 0, 0.135, 0, 0.536, 0.536, 0.036, C.ivory, 48);
    cylinder(root, 0, 0.166, 0, 0.379, 0.394, 0.035, C.dark, 40);
    cylinder(root, 0, 0.191, 0, 0.325, 0.345, 0.017, C.edge, 40);
    cylinder(signal, 0, 0.205, 0, 0.282, 0.282, 0.012, '#ffffff', 40);
    cylinder(root, 0, 0.216, 0, 0.235, 0.252, 0.017, C.inset, 40);
    for (let i = 0; i < 6; i++) {
      const angle = (i * Math.PI) / 3;
      const socket = new T.Group();
      socket.position.set(Math.sin(angle) * 0.465, 0.165, Math.cos(angle) * 0.465);
      socket.rotation.y = angle;
      box(socket, 0, 0, 0, 0.104, 0.03, 0.073, C.dark, 0.009);
      box(socket, 0, 0.017, -0.009, 0.063, 0.007, 0.025, C.brass, 0.003);
      root.add(socket);
    }
    for (const x of [-0.188, 0.188]) {
      box(root, x, 0.315, -0.405, 0.105, 0.281, 0.07, C.porcelain, 0.021);
      box(root, x, 0.37, -0.362, 0.051, 0.094, 0.013, C.brass, 0.007);
      box(root, x, 0.263, -0.363, 0.036, 0.038, 0.013, C.dark, 0.006);
    }
    const body = mesh(group, merge(root), paint);
    body.castShadow = true;
    body.receiveShadow = true;
    const light = mesh(group, merge(signal), lamp);
    light.raycast = () => {};
    const material = new T.MeshBasicMaterial({
      color: '#9ab9bb',
      transparent: true,
      opacity: 0.74,
      toneMapped: false,
    });
    const arc = mesh(
      group,
      own(new T.TorusGeometry(0.23, 0.008, 5, 48, Math.PI * 1.35)),
      material,
      0,
      0.242,
      0,
    );
    arc.rotation.x = Math.PI / 2;
    arc.raycast = () => {};
    empty = { light, arc, material };
    body.raycast = () => {};
    group.userData.rowCount = 0;
    group.userData.mode = 'empty';
  }
  function transform(entry, body = true) {
    const index = entry.slot;
    if (body) {
      entry.target.updateMatrix();
      batches[entry.kind].body.setMatrixAt(index, entry.target.matrix);
      batches[entry.kind].lights.setMatrixAt(index, entry.target.matrix);
      batches[entry.kind].dirty = true;
    }
    if (entry.kind === 'container') {
      dummy.position.set(0.387, 0.572, -0.079);
      dummy.rotation.set(entry.fan, 0, 0);
      dummy.scale.set(1, 1, 1);
      dummy.updateMatrix();
      dummy.matrix.premultiply(entry.target.matrix);
      batches.rotor.setMatrixAt(index, dummy.matrix);
      rotorDirty = true;
    }
  }
  function update(rows) {
    if (disposed) return false;
    const unique = new Map();
    for (const row of Array.isArray(rows) ? rows : []) {
      if (row && typeof row.id === 'string' && row.id) unique.set(row.id, row);
    }
    const ids = [...unique.keys()].sort(),
      next = JSON.stringify(ids);
    const membership = next !== signature;
    if (membership) {
      if (empty) empty.material.dispose();
      retire();
      signature = next;
      selected = '';
      halo.visible = marker.visible = false;
      const count = ids.length;
      mode = count === 0 ? 'empty' : count <= 8 ? 'small' : count <= 48 ? 'medium' : 'large';
      if (!count) {
        connectingHub();
        alarm(signal);
        return true;
      }
      const ordered = [...unique.values()].sort(
        (a, b) => String(a.project || '').localeCompare(String(b.project || '')) || a.id.localeCompare(b.id),
      );
      const layout = pack(count),
        models = {
          container: shared('container-' + mode, () => container(mode)),
          service: shared('service-' + mode, () => service(mode)),
        };
      batches = {};
      for (const kind of ['container', 'service'])
        batches[kind] = {
          body: batch(models[kind].body, paint, count, kind + ' · porcelain chassis'),
          lights: batch(models[kind].lights, lamp, count, kind + ' · observed health'),
        };
      batches.rotor = batch(shared('rotor', rotor), paint, count, 'Container cooling rotors');
      ordered.forEach((row, index) => {
        const gridRow = Math.floor(index / layout.columns),
          rowCount = Math.min(layout.columns, count - gridRow * layout.columns);
        const target = new T.Group();
        target.matrixAutoUpdate = false;
        target.name = String(row.label || row.service || row.id);
        target.userData.id = prefix + row.id;
        target.position.set(
          ((index % layout.columns) - (rowCount - 1) / 2) * (0.82 * layout.scale + layout.gap),
          0,
          (gridRow - (layout.rows - 1) / 2) * (0.86 * layout.scale + layout.gap),
        );
        const variation = 0.91 + (hash(row.id) % 17) / 100;
        target.scale.set(layout.scale, Math.min(layout.scale * variation, 1.32), layout.scale);
        const proxy = new T.Mesh(hitGeometry, hitMaterial);
        proxy.position.y = 0.54;
        proxy.userData.component = true;
        target.add(proxy);
        group.add(target);
        targets.push(target);
        lookup.set(target.userData.id, target);
        entries.push({
          index,
          target,
          proxy,
          id: row.id,
          row: null,
          kind: '',
          phase: (hash(row.id) % 628) / 100,
          fan: (hash(row.id) % 628) / 100,
          fanSpeed: 0,
          slot: -1,
          lift: 0,
          scale: layout.scale,
          state: null,
          tint: new T.Color(),
        });
      });
      group.userData.rowCount = count;
      group.userData.mode = mode;
      group.userData.columns = layout.columns;
      group.userData.rows = layout.rows;
    }
    let changed = membership;
    const counts = { container: 0, service: 0 };
    for (const entry of entries) {
      const row = unique.get(entry.id),
        kind = row.kind === 'service' ? 'service' : 'container';
      const health = state(row),
        old = entry.row,
        slot = counts[kind]++;
      const altered =
        !old ||
        kind !== entry.kind ||
        slot !== entry.slot ||
        health.id !== entry.state.id ||
        String(row.project) !== String(old.project) ||
        String(row.label) !== String(old.label) ||
        String(row.status) !== String(old.status) ||
        String(row.service) !== String(old.service);
      entry.row = { ...row };
      entry.kind = kind;
      entry.state = health;
      entry.slot = slot;
      entry.target.userData.kind = kind;
      entry.target.userData.row = entry.row;
      entry.target.userData.width = 0.81 * entry.scale;
      entry.target.userData.depth = 0.84 * entry.scale;
      entry.target.userData.height = (kind === 'container' ? 1.09 : 0.84) * entry.target.scale.y;
      entry.target.name = String(row.label || row.service || row.id);
      entry.proxy.scale.y = kind === 'container' ? 1.07 : 0.82;
      entry.proxy.position.y = kind === 'container' ? 0.535 : 0.41;
      if (altered) {
        entry.tint.set(health.color);
        color.set(bodyTint[hash(row.project || row.id) % bodyTint.length]);
        batches[kind].body.setColorAt(slot, color);
        transform(entry);
        changed = true;
      }
    }
    if (!changed) return false;
    if (batches)
      for (const kind of ['container', 'service']) {
        batches[kind].body.count = counts[kind];
        batches[kind].lights.count = counts[kind];
        batches[kind].body.visible = batches[kind].lights.visible = counts[kind] > 0;
        if (batches[kind].body.instanceColor) batches[kind].body.instanceColor.needsUpdate = true;
      }
    if (batches) {
      batches.rotor.count = counts.container;
      batches.rotor.visible = counts.container > 0;
    }
    alarm(signal);
    tick(lastTime, selected, 0);
    return changed;
  }
  function tick(t = 0, active = '', delta = 1 / 60, animate = true) {
    if (disposed) return false;
    t = Number.isFinite(t) ? t : 0;
    delta = Number.isFinite(delta) ? Math.max(0, delta) : 1 / 60;
    const elapsed = Math.max(0, Math.min(0.12, t - lastTime));
    if (signal && lenses) {
      lenses.uniforms.phase.value =
        animate && signal.level !== 'watch' ? t * (signal.level === 'critical' ? 3.8 : 2.55) : -1;
    }
    lastTime = t;
    const alpha = delta >= 1 ? 1 : 1 - Math.exp(-13 * Math.min(delta, 0.12));
    selected = typeof active === 'string' ? active : '';
    let moving = false;
    if (empty) {
      empty.arc.rotation.z = t * 0.16;
      empty.material.opacity = 0.66 + Math.sin(t * 0.9) * 0.055;
      empty.light.material = lamp;
      lamp.color.set('#a9c2c2');
      halo.visible = false;
      return false;
    }
    lamp.color.set('#ffffff');
    halo.visible = marker.visible = false;
    for (const entry of entries) {
      const activeItem = entry.target.userData.id === selected;
      const lift = activeItem ? Math.min(0.104, 0.037 + entry.scale * 0.055) : 0;
      entry.lift += (lift - entry.lift) * alpha;
      if (Math.abs(lift - entry.lift) < 0.00004) entry.lift = lift;
      const lifted = Math.abs(entry.target.position.y - entry.lift) > 0.000001;
      entry.target.position.y = entry.lift;
      const previousFan = entry.fan;
      if (delta >= 1 && t === 0) entry.fan = entry.phase;
      else if (entry.kind === 'container' && elapsed) {
        entry.fanSpeed += (entry.state.speed * 1.7 - entry.fanSpeed) * alpha;
        if (entry.fanSpeed < 0.0001) entry.fanSpeed = 0;
        entry.fan += entry.fanSpeed * elapsed;
      }
      if (lifted || previousFan !== entry.fan) transform(entry, lifted);
      moving ||= Math.abs(lift - entry.lift) > 0.00004;
      color.copy(entry.tint);
      const brightness =
        1 -
        entry.state.pulse +
        Math.sin(t * (entry.state.id === 'failed' ? 2.2 : 1.4) + entry.phase) * entry.state.pulse +
        (activeItem ? 0.055 : 0);
      color.multiplyScalar(brightness);
      batches[entry.kind].lights.setColorAt(entry.slot, color);
      if (activeItem) {
        marker.visible = true;
        marker.position.copy(entry.target.position);
        marker.position.y += entry.target.userData.height + entry.scale * (0.26 + Math.sin(t * 2.7) * 0.034);
        marker.scale.set(0.112, 0.16, 0.112).multiplyScalar(entry.scale);
        marker.rotation.y = t * 0.85;
        halo.visible = true;
        halo.position.set(entry.target.position.x, 0.013, entry.target.position.z);
        halo.scale.set(entry.scale, entry.scale * 1.04, 1);
        haloMaterial.color.copy(entry.tint);
        haloMaterial.opacity = 0.69 + (t ? Math.sin(t * 2) * 0.045 : 0);
      }
    }
    if (batches) {
      if (rotorDirty) batches.rotor.instanceMatrix.needsUpdate = true;
      rotorDirty = false;
      for (const kind of ['container', 'service']) {
        if (batches[kind].dirty) {
          batches[kind].body.instanceMatrix.needsUpdate = true;
          batches[kind].lights.instanceMatrix.needsUpdate = true;
          batches[kind].dirty = false;
        }
        if (batches[kind].lights.instanceColor) batches[kind].lights.instanceColor.needsUpdate = true;
      }
    }
    return moving;
  }
  function locate(id) {
    return lookup.get(id) || null;
  }
  function dispose() {
    if (disposed) return;
    if (empty) empty.material.dispose();
    retire();
    halo.removeFromParent();
    marker.removeFromParent();
    marker.geometry.dispose();
    hitGeometry.dispose();
    haloGeometry.dispose();
    paint.dispose();
    lamp.dispose();
    lenses?.dispose();
    hitMaterial.dispose();
    haloMaterial.dispose();
    disposed = true;
  }
  update([]);
  return { group, update, tick, alarm, targets, locate, dispose };
}
