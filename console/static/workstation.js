// Small physical props for the Eden island, finished for free orbit. Main controls face +Z.
// Materials and geometry stay local to each returned group for scene disposal.
const colors = {
  ivory: '#eeeade',
  paper: '#fffaf0',
  chalk: '#f5f2e8',
  edge: '#d3cebc',
  graphite: '#243b41',
  midnight: '#102d34',
  ink: '#16373c',
  slate: '#476068',
  emerald: '#247a65',
  teal: '#4caa93',
  mint: '#a8ddbd',
  paleMint: '#d0e7ce',
  brass: '#bd9454',
  gold: '#dfbd77',
  soil: '#455143',
  leaf: '#578c59',
  darkLeaf: '#306c50',
};

function materials(THREE) {
  const satin = (color) => new THREE.MeshStandardMaterial({ color, roughness: 0.66, metalness: 0.04 });
  return {
    ivory: satin(colors.ivory),
    paper: satin(colors.paper),
    chalk: satin(colors.chalk),
    edge: satin(colors.edge),
    graphite: satin(colors.graphite),
    ink: satin(colors.ink),
    slate: satin(colors.slate),
    teal: satin(colors.teal),
    emerald: satin(colors.emerald),
    mint: satin(colors.mint),
    paleMint: satin(colors.paleMint),
    soil: satin(colors.soil),
    leaf: satin(colors.leaf),
    darkLeaf: satin(colors.darkLeaf),
    brass: new THREE.MeshStandardMaterial({
      color: colors.brass,
      roughness: 0.36,
      metalness: 0.65,
    }),
    gold: new THREE.MeshStandardMaterial({
      color: colors.gold,
      roughness: 0.4,
      metalness: 0.42,
    }),
    screen: new THREE.MeshStandardMaterial({
      color: colors.midnight,
      emissive: colors.midnight,
      emissiveIntensity: 0.12,
      roughness: 0.25,
    }),
    code: new THREE.MeshStandardMaterial({
      color: colors.mint,
      emissive: colors.teal,
      emissiveIntensity: 0.24,
      roughness: 0.48,
    }),
    glass: new THREE.MeshPhysicalMaterial({
      color: colors.teal,
      roughness: 0.24,
      metalness: 0.14,
      clearcoat: 0.8,
      clearcoatRoughness: 0.18,
    }),
  };
}

function rod(THREE, kit, parent, from, to, radius, material) {
  const a = new THREE.Vector3(...from),
    b = new THREE.Vector3(...to);
  const direction = b.clone().sub(a),
    midpoint = a.clone().add(b).multiplyScalar(0.5);
  const mesh = kit.cylinder(
    parent,
    midpoint.x,
    midpoint.y,
    midpoint.z,
    radius,
    radius,
    direction.length(),
    material,
    12,
  );
  mesh.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), direction.normalize());
  return mesh;
}

function leaf(kit, parent, position, size, angle, material) {
  const mesh = kit.ball(parent, position[0], position[1], position[2], 1, material);
  mesh.scale.set(size[0], size[1], size[2]);
  mesh.rotation.set(angle[0], angle[1], angle[2]);
  return mesh;
}

export function workstation(THREE, kit) {
  const group = new THREE.Group();
  group.name = 'Eden / local Mac workstation';
  const m = materials(THREE);
  const animatedParts = [];
  const box = (x, y, z, width, height, depth, material, radius = 0) =>
    kit.box(group, x, y, z, width, height, depth, material, radius);

  // A warm, lightly chamfered writing desk, grounded on four fine square legs.
  box(0, 0.76, 0, 2.68, 0.12, 1.66, m.ivory, 0.055);
  box(0, 0.698, 0, 2.43, 0.025, 1.43, m.edge, 0.012);
  for (const x of [-1.12, 1.12]) {
    for (const z of [-0.61, 0.61]) {
      box(x, 0.35, z, 0.085, 0.7, 0.085, m.ivory, 0.012);
      box(x, 0.026, z, 0.088, 0.052, 0.088, m.brass, 0.012);
    }
  }
  box(0, 0.29, -0.61, 2.25, 0.038, 0.035, m.edge, 0.01);
  box(0.88, 0.637, 0.245, 0.37, 0.117, 0.68, m.chalk, 0.025);
  box(0.88, 0.636, 0.596, 0.137, 0.018, 0.023, m.brass, 0.008);

  // The monitor has a substantial porcelain edge and a very shallow graphite back.
  box(-0.12, 1.466, -0.31, 1.77, 1.035, 0.135, m.chalk, 0.065);
  box(-0.12, 1.466, -0.388, 1.6, 0.91, 0.035, m.edge, 0.05);
  box(-0.12, 1.485, -0.234, 1.602, 0.846, 0.019, m.screen, 0.035);
  box(-0.12, 1.051, -0.231, 1.52, 0.072, 0.023, m.ivory, 0.015);
  const camera = kit.ball(group, -0.12, 1.95, -0.233, 0.012, m.graphite);
  camera.scale.z = 0.35;
  const power = kit.ball(group, 0.622, 1.049, -0.215, 0.007, m.code);
  power.scale.z = 0.38;
  kit.cylinder(group, -0.12, 0.914, -0.33, 0.045, 0.06, 0.2, m.edge, 24);
  box(-0.12, 0.842, -0.31, 0.45, 0.035, 0.33, m.ivory, 0.028);
  box(-0.12, 0.824, -0.31, 0.37, 0.007, 0.26, m.graphite, 0.02);

  // Rear machining, ports and a curved cable remain readable from behind.
  box(-0.12, 1.468, -0.413, 1.135, 0.63, 0.018, m.ivory, 0.035);
  const rearVent = new THREE.InstancedMesh(new THREE.BoxGeometry(0.061, 0.016, 0.009), m.graphite, 10);
  const portTransform = new THREE.Object3D();
  for (let i = 0; i < 10; i++) {
    portTransform.position.set(-0.489 + i * 0.082, 1.221, -0.427);
    portTransform.updateMatrix();
    rearVent.setMatrixAt(i, portTransform.matrix);
  }
  rearVent.instanceMatrix.needsUpdate = true;
  group.add(rearVent);
  const rearPorts = new THREE.InstancedMesh(new THREE.BoxGeometry(0.047, 0.027, 0.011), m.graphite, 4);
  for (let i = 0; i < 4; i++) {
    portTransform.position.set(0.235 + i * 0.068, 1.112, -0.418);
    portTransform.updateMatrix();
    rearPorts.setMatrixAt(i, portTransform.matrix);
  }
  rearPorts.instanceMatrix.needsUpdate = true;
  group.add(rearPorts);
  leaf(kit, group, [-0.158, 1.493, -0.429], [0.069, 0.127, 0.013], [0.04, 0, 0.62], m.emerald);
  leaf(kit, group, [-0.037, 1.522, -0.43], [0.048, 0.095, 0.013], [0, 0, -0.55], m.brass);
  const cableCurve = new THREE.CatmullRomCurve3([
    new THREE.Vector3(-0.12, 1.011, -0.424),
    new THREE.Vector3(-0.1, 0.874, -0.52),
    new THREE.Vector3(0.05, 0.775, -0.788),
    new THREE.Vector3(0.27, 0.44, -0.745),
    new THREE.Vector3(0.43, 0.328, -0.628),
  ]);
  const cable = new THREE.Mesh(new THREE.TubeGeometry(cableCurve, 24, 0.013, 8, false), m.graphite);
  cable.castShadow = true;
  group.add(cable);

  // A tiny editor, composed of real raised strokes rather than a texture asset.
  const screenZ = -0.219;
  box(-0.12, 1.851, screenZ, 1.55, 0.082, 0.008, m.graphite, 0.012);
  box(-0.774, 1.464, screenZ, 0.24, 0.69, 0.008, m.ink, 0.008);
  for (const [index, material] of [m.gold, m.paleMint, m.teal].entries()) {
    const dot = kit.ball(group, -0.822 + index * 0.045, 1.852, -0.208, 0.012, material);
    dot.scale.z = 0.3;
  }
  box(-0.405, 1.852, -0.207, 0.3, 0.019, 0.008, m.slate, 0.005);
  box(0.475, 1.852, -0.207, 0.18, 0.019, 0.008, m.emerald, 0.005);
  const editorRows = [
    { y: 1.735, x: -0.458, width: 0.32, color: m.gold, tail: 0.21 },
    { y: 1.658, x: -0.365, width: 0.38, color: m.code, tail: 0.25 },
    { y: 1.581, x: -0.275, width: 0.43, color: m.paleMint, tail: 0.18 },
    { y: 1.504, x: -0.313, width: 0.35, color: m.code, tail: 0.31 },
    { y: 1.427, x: -0.198, width: 0.58, color: m.code, tail: 0.12 },
    { y: 1.35, x: -0.371, width: 0.3, color: m.paleMint, tail: 0.23 },
    { y: 1.273, x: -0.462, width: 0.22, color: m.gold, tail: 0.14 },
  ];
  let typingStroke;
  editorRows.forEach((row, index) => {
    const stroke = box(row.x, row.y, -0.205, row.width, 0.025, 0.009, row.color, 0.008);
    if (index === 4) {
      typingStroke = stroke;
      animatedParts.push(stroke);
    }
    box(row.x + row.width / 2 + row.tail / 2 + 0.043, row.y, -0.205, row.tail, 0.018, 0.008, m.slate, 0.006);
    box(-0.617, row.y, -0.207, 0.022, 0.019, 0.006, m.slate, 0.004);
    if (index < 4)
      box(
        -0.784,
        row.y,
        -0.207,
        0.12 - (index % 2) * 0.027,
        0.018,
        0.006,
        index === 1 ? m.code : m.slate,
        0.004,
      );
  });
  box(-0.12, 1.103, -0.208, 1.55, 0.023, 0.008, m.emerald, 0.005);
  const cursor = box(0.11, 1.427, -0.198, 0.011, 0.041, 0.01, m.code, 0.003);
  animatedParts.push(cursor);

  // Low-profile keyboard. One instanced mesh carries thirty individually lit keys.
  const keyboard = new THREE.Group();
  keyboard.position.set(-0.19, 0.844, 0.402);
  keyboard.rotation.y = -0.025;
  group.add(keyboard);
  kit.box(keyboard, 0, 0, 0, 0.88, 0.036, 0.343, m.edge, 0.021);
  kit.box(keyboard, 0, 0.019, 0, 0.857, 0.014, 0.325, m.ivory, 0.018);
  const keyGeometry = new THREE.BoxGeometry(0.061, 0.012, 0.051);
  const keys = new THREE.InstancedMesh(keyGeometry, m.paper, 30);
  const keyTransform = new THREE.Object3D();
  for (let row = 0; row < 3; row++) {
    for (let col = 0; col < 10; col++) {
      keyTransform.position.set(-0.358 + col * 0.0795, 0.033, -0.115 + row * 0.076);
      keyTransform.updateMatrix();
      keys.setMatrixAt(row * 10 + col, keyTransform.matrix);
    }
  }
  keys.castShadow = true;
  keys.receiveShadow = true;
  keys.instanceMatrix.needsUpdate = true;
  keyboard.add(keys);
  kit.box(keyboard, 0, 0.033, 0.115, 0.34, 0.012, 0.047, m.paper, 0.006);
  for (const x of [-0.35, -0.25, 0.25, 0.35])
    kit.box(keyboard, x, 0.033, 0.115, 0.061, 0.012, 0.047, m.paper, 0.004);

  // Soft graphite desk mat, pale wireless mouse and its discreet center seam.
  box(0.603, 0.826, 0.409, 0.37, 0.009, 0.45, m.graphite, 0.055);
  const mouse = kit.ball(group, 0.603, 0.854, 0.412, 1, m.chalk);
  mouse.scale.set(0.088, 0.047, 0.145);
  box(0.603, 0.897, 0.372, 0.006, 0.004, 0.09, m.edge, 0.002);

  // A notebook and a brass pen sit to the monitor's right, clear of the screen.
  const notebook = new THREE.Group();
  notebook.position.set(1.035, 0.845, -0.27);
  notebook.rotation.y = -0.12;
  group.add(notebook);
  kit.box(notebook, 0, 0, 0, 0.35, 0.038, 0.48, m.emerald, 0.016);
  kit.box(notebook, 0.007, 0.025, 0, 0.33, 0.017, 0.455, m.paper, 0.009);
  const notebookCover = new THREE.Group();
  notebookCover.position.set(-0.175, 0.039, 0);
  notebookCover.name = 'Hinged source notebook cover';
  notebook.add(notebookCover);
  kit.box(notebookCover, 0.175, 0, 0, 0.35, 0.014, 0.48, m.paleMint, 0.012);
  kit.box(notebookCover, 0.048, 0.011, 0, 0.013, 0.008, 0.46, m.brass, 0.002);
  rod(THREE, kit, notebookCover, [0.22, 0.029, -0.16], [0.263, 0.029, 0.155], 0.009, m.brass);
  animatedParts.push(notebookCover);

  // Ceramic pot and an asymmetrical little rubber plant give the desk a living edge.
  const px = -1.087,
    pz = 0.309;
  kit.cylinder(group, px, 0.924, pz, 0.123, 0.087, 0.2, m.chalk, 32);
  kit.cylinder(group, px, 1.027, pz, 0.126, 0.126, 0.025, m.ivory, 32);
  kit.cylinder(group, px, 1.042, pz, 0.109, 0.109, 0.008, m.soil, 24);
  rod(THREE, kit, group, [px, 1.045, pz], [px - 0.012, 1.367, pz - 0.012], 0.009, m.darkLeaf);
  const leaves = [
    {
      p: [px - 0.078, 1.176, pz + 0.005],
      s: [0.054, 0.116, 0.024],
      r: [0.28, 0.12, 0.88],
      m: m.leaf,
    },
    {
      p: [px + 0.083, 1.207, pz + 0.012],
      s: [0.058, 0.126, 0.024],
      r: [-0.2, 0.22, -0.92],
      m: m.darkLeaf,
    },
    {
      p: [px - 0.08, 1.299, pz - 0.011],
      s: [0.058, 0.13, 0.025],
      r: [0.18, -0.25, 0.68],
      m: m.darkLeaf,
    },
    {
      p: [px + 0.069, 1.324, pz - 0.028],
      s: [0.051, 0.109, 0.022],
      r: [0.36, 0.34, -0.67],
      m: m.leaf,
    },
    {
      p: [px - 0.005, 1.391, pz - 0.018],
      s: [0.049, 0.101, 0.023],
      r: [0.07, -0.12, 0.07],
      m: m.leaf,
    },
  ];
  const canopy = new THREE.Group();
  canopy.position.set(px, 1.11, pz);
  group.add(canopy);
  leaves.forEach((item) =>
    leaf(kit, canopy, [item.p[0] - px, item.p[1] - 1.11, item.p[2] - pz], item.s, item.r, item.m),
  );
  animatedParts.push(canopy);
  group.userData = {
    kind: 'workstation',
    label: 'Operator workstation',
    animatedParts,
    tick(timeSeconds, activeAmount = 0) {
      const t = Number.isFinite(timeSeconds) ? timeSeconds : 0;
      const active = Math.max(0, Math.min(1, Number(activeAmount) || 0));
      const typing = 0.982 + Math.sin(t * (1.05 + active * 0.55)) * (0.012 + active * 0.1);
      typingStroke.scale.x = typing;
      typingStroke.position.x = -0.198 - 0.58 / 2 + (0.58 * typing) / 2;
      cursor.position.x = -0.198 - 0.58 / 2 + 0.58 * typing + 0.014;
      cursor.visible = Math.sin(t * 5.2) > -0.46;
      m.code.emissiveIntensity = 0.22 + active * 0.12 + Math.sin(t * 0.8) * 0.025;
      notebookCover.rotation.z = active * (0.11 + Math.sin(t * 0.7) * 0.012);
      canopy.rotation.z = Math.sin(t * 0.73) * (0.009 + active * 0.008);
      canopy.rotation.x = Math.cos(t * 0.56) * 0.007;
    },
  };
  return group;
}

export function repository(THREE, kit) {
  const group = new THREE.Group();
  group.name = 'Eden / source repository vault';
  const m = materials(THREE);
  const animatedParts = [];
  const box = (x, y, z, width, height, depth, material, radius = 0) =>
    kit.box(group, x, y, z, width, height, depth, material, radius);

  // A shallow architectural plinth anchors the vault and its source volumes.
  box(0, 0.065, 0, 2.07, 0.13, 1.67, m.ivory, 0.075);
  box(0, 0.137, 0, 1.94, 0.025, 1.53, m.edge, 0.05);
  box(-0.18, 0.758, -0.632, 1.39, 1.214, 0.13, m.chalk, 0.06);
  box(-0.8175, 0.758, -0.003, 0.115, 1.214, 1.12, m.chalk, 0.034);
  box(0.4575, 0.758, -0.003, 0.115, 1.214, 1.12, m.chalk, 0.034);
  box(-0.18, 1.3075, -0.003, 1.2, 0.115, 1.12, m.chalk, 0.034);
  box(-0.18, 0.2085, -0.003, 1.2, 0.115, 1.12, m.chalk, 0.034);
  box(-0.18, 0.758, -0.558, 1.13, 0.94, 0.017, m.screen, 0.016);
  for (const y of [0.585, 0.974]) box(-0.18, y, -0.025, 1.13, 0.027, 1.0, m.brass, 0.009);
  for (const [x, material] of [
    [-0.48, m.emerald],
    [-0.17, m.paleMint],
    [0.14, m.graphite],
  ]) {
    box(x, 0.744, -0.08, 0.245, 0.28, 0.59, material, 0.024);
    box(x, 0.787, 0.222, 0.12, 0.028, 0.011, m.ivory, 0.005);
  }
  const sourceFolio = new THREE.Group();
  sourceFolio.position.set(-0.15, 1.105, -0.05);
  sourceFolio.name = 'Archived revision folio';
  group.add(sourceFolio);
  kit.box(sourceFolio, 0, 0, 0, 0.6, 0.18, 0.58, m.emerald, 0.022);
  kit.box(sourceFolio, 0, 0.014, 0.295, 0.46, 0.12, 0.017, m.paper, 0.008);
  animatedParts.push(sourceFolio);
  const jamb = new THREE.Shape();
  const halfWidth = 0.6325,
    halfHeight = 0.5425,
    corner = 0.045;
  jamb.moveTo(-halfWidth + corner, -halfHeight);
  jamb.lineTo(halfWidth - corner, -halfHeight);
  jamb.quadraticCurveTo(halfWidth, -halfHeight, halfWidth, -halfHeight + corner);
  jamb.lineTo(halfWidth, halfHeight - corner);
  jamb.quadraticCurveTo(halfWidth, halfHeight, halfWidth - corner, halfHeight);
  jamb.lineTo(-halfWidth + corner, halfHeight);
  jamb.quadraticCurveTo(-halfWidth, halfHeight, -halfWidth, halfHeight - corner);
  jamb.lineTo(-halfWidth, -halfHeight + corner);
  jamb.quadraticCurveTo(-halfWidth, -halfHeight, -halfWidth + corner, -halfHeight);
  const opening = new THREE.Path();
  opening.moveTo(-0.575, -0.485);
  opening.lineTo(-0.575, 0.485);
  opening.lineTo(0.575, 0.485);
  opening.lineTo(0.575, -0.485);
  opening.closePath();
  jamb.holes.push(opening);
  const frame = new THREE.Mesh(
    new THREE.ExtrudeGeometry(jamb, {
      depth: 0.045,
      bevelEnabled: true,
      bevelSize: 0.006,
      bevelThickness: 0.006,
      bevelSegments: 2,
      steps: 1,
      curveSegments: 6,
    }),
    m.graphite,
  );
  frame.position.set(-0.18, 0.758, 0.567);
  frame.castShadow = true;
  group.add(frame);
  const firstDoorChild = group.children.length;
  box(-0.18, 0.758, 0.622, 1.171, 0.99, 0.06, m.glass, 0.047);
  box(-0.18, 1.237, 0.661, 1.0, 0.014, 0.008, m.mint, 0.005);
  box(-0.18, 0.278, 0.661, 1.0, 0.014, 0.008, m.emerald, 0.005);

  // Proud brass hinge barrels and their tiny mounting plates catch the side light.
  for (const y of [0.425, 1.08]) {
    box(-0.775, y, 0.637, 0.083, 0.137, 0.055, m.emerald, 0.013);
    kit.cylinder(group, -0.788, y, 0.674, 0.027, 0.027, 0.177, m.brass, 20);
    kit.cylinder(group, -0.788, y + 0.091, 0.674, 0.033, 0.033, 0.012, m.gold, 20);
    kit.cylinder(group, -0.788, y - 0.091, 0.674, 0.033, 0.033, 0.012, m.gold, 20);
  }

  // A real wheel with three spokes, mounted perpendicular to the front of the safe.
  const dial = kit.cylinder(group, -0.173, 0.774, 0.672, 0.17, 0.17, 0.026, m.graphite, 40);
  dial.rotation.x = Math.PI / 2;
  const dialInset = kit.cylinder(group, -0.173, 0.774, 0.692, 0.14, 0.14, 0.022, m.edge, 40);
  dialInset.rotation.x = Math.PI / 2;
  const wheelParts = [];
  const wheel = new THREE.Mesh(new THREE.TorusGeometry(0.117, 0.016, 10, 40), m.brass);
  wheel.position.set(-0.173, 0.774, 0.73);
  wheel.castShadow = true;
  group.add(wheel);
  wheelParts.push(wheel);
  for (const angle of [Math.PI / 2, (Math.PI * 7) / 6, (Math.PI * 11) / 6]) {
    wheelParts.push(
      rod(
        THREE,
        kit,
        group,
        [-0.173, 0.774, 0.73],
        [-0.173 + Math.cos(angle) * 0.112, 0.774 + Math.sin(angle) * 0.112, 0.73],
        0.012,
        m.brass,
      ),
    );
  }
  const hub = kit.cylinder(group, -0.173, 0.774, 0.741, 0.039, 0.039, 0.027, m.gold, 24);
  hub.rotation.x = Math.PI / 2;
  wheelParts.push(hub);
  box(-0.18, 0.454, 0.661, 0.246, 0.068, 0.011, m.ivory, 0.01);
  box(-0.18, 0.454, 0.67, 0.132, 0.011, 0.008, m.brass, 0.003);
  for (const x of [-0.635, 0.275])
    for (const y of [0.356, 1.16]) {
      const screw = kit.ball(group, x, y, 0.658, 0.013, m.brass);
      screw.scale.z = 0.3;
    }

  const doorChildren = group.children.slice(firstDoorChild);
  const door = new THREE.Group();
  door.name = 'Hinged repository door';
  door.position.set(-0.788, 0, 0.674);
  group.add(door);
  group.updateMatrixWorld(true);
  doorChildren.forEach((mesh) => door.attach(mesh));
  const mechanism = new THREE.Group();
  mechanism.position.set(-0.173, 0.774, 0.73);
  group.add(mechanism);
  group.updateMatrixWorld(true);
  wheelParts.forEach((mesh) => mechanism.attach(mesh));
  door.attach(mechanism);
  animatedParts.push(door, mechanism);

  // Finished side and back plates reward an orbit around the source vault.
  box(0.523, 0.765, -0.035, 0.018, 0.65, 0.82, m.emerald, 0.014);
  for (const z of [-0.3, -0.1, 0.1, 0.3]) box(0.536, 0.765, z, 0.009, 0.43, 0.018, m.brass, 0.005);
  box(-0.18, 0.773, -0.707, 0.98, 0.78, 0.018, m.graphite, 0.025);
  box(-0.18, 0.773, -0.719, 0.83, 0.63, 0.009, m.ivory, 0.014);
  for (const x of [-0.584, 0.224])
    for (const y of [0.47, 1.075]) {
      const rivet = kit.ball(group, x, y, -0.728, 0.012, m.brass);
      rivet.scale.z = 0.35;
    }
  rod(THREE, kit, group, [-0.31, 0.61, -0.733], [-0.31, 0.95, -0.733], 0.015, m.emerald);
  rod(THREE, kit, group, [-0.31, 0.73, -0.733], [0.02, 0.95, -0.733], 0.015, m.emerald);
  for (const [x, y] of [
    [-0.31, 0.61],
    [-0.31, 0.95],
    [0.02, 0.95],
  ]) {
    const node = kit.ball(group, x, y, -0.738, 0.034, m.emerald);
    node.scale.z = 0.35;
  }

  // The top sculpture makes the repository readable as a branchable source vault.
  box(-0.133, 1.386, -0.09, 0.64, 0.035, 0.39, m.ivory, 0.018);
  rod(THREE, kit, group, [-0.278, 1.431, -0.09], [-0.278, 1.634, -0.09], 0.018, m.emerald);
  rod(THREE, kit, group, [-0.278, 1.489, -0.09], [0.055, 1.634, -0.09], 0.018, m.emerald);
  for (const [x, y, material] of [
    [-0.278, 1.431, m.brass],
    [-0.278, 1.634, m.emerald],
    [0.055, 1.634, m.emerald],
  ]) {
    const node = kit.ball(group, x, y, -0.09, 0.042, material);
    node.scale.z = 0.53;
    const inset = kit.ball(group, x, y, -0.064, 0.018, m.paleMint);
    inset.scale.z = 0.3;
  }

  const revisionBead = kit.ball(group, -0.278, 1.45, -0.04, 0.024, m.gold);
  animatedParts.push(revisionBead);

  // A short row of source volumes, each with a separate spine and brass title mark.
  const volumes = [
    { x: 0.666, height: 0.58, color: m.graphite },
    { x: 0.797, height: 0.7, color: m.emerald },
    { x: 0.929, height: 0.62, color: m.paleMint },
  ];
  for (const volume of volumes) {
    const y = 0.17 + volume.height / 2;
    box(volume.x, y, -0.223, 0.111, volume.height, 0.65, volume.color, 0.017);
    box(volume.x, y, 0.108, 0.077, volume.height - 0.04, 0.015, m.paper, 0.004);
    box(volume.x, y + volume.height * 0.18, 0.121, 0.048, 0.014, 0.008, m.brass, 0.003);
    box(volume.x, 0.226, 0.12, 0.05, 0.014, 0.008, m.edge, 0.003);
  }
  const archive = new THREE.Group();
  archive.position.set(0.791, 0.2, 0.486);
  archive.rotation.y = -0.07;
  group.add(archive);
  kit.box(archive, 0, 0, 0, 0.407, 0.072, 0.36, m.graphite, 0.018);
  kit.box(archive, 0.012, 0.048, 0, 0.38, 0.036, 0.335, m.paper, 0.01);
  kit.box(archive, 0.012, 0.076, 0, 0.41, 0.02, 0.36, m.paleMint, 0.012);

  // One restrained succulent balances the geometry without competing with the symbol.
  kit.cylinder(group, -0.672, 1.434, -0.459, 0.082, 0.057, 0.137, m.ivory, 24);
  kit.cylinder(group, -0.672, 1.505, -0.459, 0.073, 0.073, 0.008, m.soil, 24);
  for (const [x, z, tilt, material] of [
    [-0.052, 0.012, 0.65, m.leaf],
    [0.052, -0.012, -0.63, m.darkLeaf],
    [0.004, 0.04, 0.12, m.leaf],
  ])
    leaf(kit, group, [-0.672 + x, 1.552, -0.459 + z], [0.034, 0.07, 0.022], [0.18, 0, tilt], material);

  animatedParts.push(archive);
  group.userData = {
    kind: 'repository',
    label: 'Source repository',
    animatedParts,
    tick(timeSeconds, activeAmount = 0) {
      const t = Number.isFinite(timeSeconds) ? timeSeconds : 0;
      const active = Math.max(0, Math.min(1, Number(activeAmount) || 0));
      door.rotation.y = -active * (0.22 + Math.sin(t * 0.63) * 0.009);
      mechanism.rotation.z = Math.sin(t * 0.82) * active * 0.115;
      sourceFolio.position.y = 1.105 + active * (0.016 + Math.sin(t * 0.91) * 0.006);
      sourceFolio.position.z = -0.05 + active * 0.075;
      archive.position.y = 0.2 + active * (0.015 + Math.sin(t * 0.7) * 0.004);
      archive.rotation.y = -0.07 + Math.sin(t * 0.6) * active * 0.018;
      const progress = (((t * 0.105) % 1) + 1) % 1;
      if (progress < 0.38) {
        revisionBead.position.set(-0.278, 1.431 + (progress / 0.38) * 0.058, -0.04);
      } else {
        const branch = (progress - 0.38) / 0.62;
        revisionBead.position.set(-0.278 + branch * 0.333, 1.489 + branch * 0.145, -0.04);
      }
      revisionBead.scale.setScalar(1 + active * 0.14 + Math.sin(t * 1.1) * 0.025);
      m.glass.clearcoat = 0.75 + active * 0.2;
    },
  };
  return group;
}
