/** Architectural miniature for Eden Control. +Z is the front, ground is y=0. */
export function tower(THREE, kit) {
  const root = new THREE.Group();
  root.name = 'Eden Control · coordinator';
  const { box, cylinder, mat } = kit;
  const C = {
    porcelain: '#e9eadb',
    highlight: '#fcf9e9',
    stone: '#b9c9b9',
    graphite: '#243c37',
    deep: '#132b29',
    inset: '#0d2423',
    teal: '#537f73',
    green: '#44856a',
    moss: '#709a68',
    brass: '#bba36e',
    gold: '#d9c596',
    aqua: '#83d8c1',
  };
  const brass = new THREE.MeshStandardMaterial({ color: C.brass, roughness: 0.37, metalness: 0.62 });
  const satin = new THREE.MeshStandardMaterial({ color: C.highlight, roughness: 0.63, metalness: 0.06 });
  const dark = new THREE.MeshStandardMaterial({ color: C.deep, roughness: 0.58, metalness: 0.22 });
  const glass = new THREE.MeshStandardMaterial({
    color: '#78ccbb',
    transparent: true,
    opacity: 0.17,
    roughness: 0.12,
    metalness: 0.03,
    depthWrite: false,
    side: THREE.DoubleSide,
  });
  const signal = new THREE.MeshStandardMaterial({
    color: '#acf1ca',
    roughness: 0.3,
    emissive: '#59c6a4',
    emissiveIntensity: 0.75,
  });
  const stemMaterial = new THREE.MeshStandardMaterial({ color: '#44745b', roughness: 0.95 });
  const ledMaterial = new THREE.MeshBasicMaterial({ color: '#ffffff', toneMapped: false });
  const animatedRotors = [];

  function mesh(geometry, material, parent = root) {
    const item = new THREE.Mesh(geometry, material);
    item.castShadow = true;
    item.receiveShadow = true;
    parent.add(item);
    return item;
  }
  function ring(parent, x, y, z, radius, tube, material, rx = Math.PI / 2) {
    const item = mesh(new THREE.TorusGeometry(radius, tube, 6, 56), material, parent);
    item.position.set(x, y, z);
    item.rotation.x = rx;
    return item;
  }
  function instances(geometry, material, transforms, parent = root) {
    const batch = new THREE.InstancedMesh(geometry, material, transforms.length);
    const dummy = new THREE.Object3D();
    transforms.forEach((value, index) => {
      dummy.position.set(...value.position);
      dummy.rotation.set(...(value.rotation || [0, 0, 0]));
      dummy.scale.set(...(value.scale || [1, 1, 1]));
      dummy.updateMatrix();
      batch.setMatrixAt(index, dummy.matrix);
      if (value.color) batch.setColorAt(index, new THREE.Color(value.color));
    });
    batch.instanceMatrix.needsUpdate = true;
    if (batch.instanceColor) batch.instanceColor.needsUpdate = true;
    batch.castShadow = true;
    batch.receiveShadow = true;
    parent.add(batch);
    return batch;
  }
  function tube(points, radius, material, parent = root) {
    const curve = new THREE.CatmullRomCurve3(points.map((point) => new THREE.Vector3(...point)));
    return mesh(
      new THREE.TubeGeometry(curve, Math.max(14, points.length * 5), radius, 6, false),
      material,
      parent,
    );
  }

  // A low, layered foundation and four small articulated feet.
  for (const x of [-0.9, 0.9])
    for (const z of [-0.7, 0.7]) {
      box(root, x, 0.07, z, 0.26, 0.14, 0.29, C.graphite, 0.05);
      cylinder(root, x, 0.16, z, 0.072, 0.09, 0.13, brass, 12);
    }
  box(root, 0, 0.255, 0, 2.26, 0.15, 1.98, C.graphite, 0.09);
  box(root, 0, 0.375, 0, 2.18, 0.16, 1.91, satin, 0.07);
  box(root, 0, 0.465, 0, 1.96, 0.035, 1.69, C.stone, 0.015);
  box(root, 0, 0.29, 1.002, 1.62, 0.022, 0.021, brass, 0.009);
  box(root, 0, 0.425, 0.97, 0.8, 0.018, 0.018, C.porcelain, 0.006);

  // The frame has real openings and recesses, rather than a solid decorated cube.
  box(root, 0, 1.12, -0.755, 1.86, 1.28, 0.12, C.graphite, 0.035);
  box(root, -0.965, 1.12, -0.015, 0.13, 1.28, 1.52, C.porcelain, 0.035);
  box(root, 0.965, 1.12, -0.015, 0.13, 1.28, 1.52, C.porcelain, 0.035);
  box(root, 0, 0.545, 0, 1.92, 0.13, 1.68, C.graphite, 0.025);
  box(root, 0, 1.775, 0, 1.96, 0.14, 1.72, satin, 0.035);
  for (const x of [-1.005, 1.005])
    for (const z of [-0.785, 0.785]) {
      box(root, x, 1.84, z, 0.15, 2.77, 0.16, satin, 0.045);
      box(root, x, 0.58, z, 0.168, 0.13, 0.177, C.stone, 0.018);
      box(root, x, 3.105, z, 0.168, 0.13, 0.177, C.stone, 0.018);
    }

  // Six removable blades, with individual handles, status lights and fine slots.
  box(root, 0, 1.14, 0.704, 1.77, 1.12, 0.13, C.inset, 0.035);
  const slots = [],
    statusDots = [],
    inscriptions = [],
    frontLights = [];
  for (let row = 0; row < 6; row++) {
    const y = 0.675 + row * 0.181;
    box(root, 0, y, 0.787, 1.72, 0.145, 0.16, C.stone, 0.025);
    box(root, 0, y, 0.866, 1.55, 0.105, 0.035, dark, 0.015);
    box(root, 0.604, y, 0.898, 0.185, 0.025, 0.042, brass, 0.012);
    box(root, 0.52, y, 0.885, 0.022, 0.046, 0.023, C.graphite, 0.006);
    box(root, 0.687, y, 0.885, 0.022, 0.046, 0.023, C.graphite, 0.006);
    frontLights.push({ position: [-0.684, y, 0.89], color: row === 5 ? '#84c4c7' : '#9bd6b1' });
    for (let slot = 0; slot < 8; slot++) slots.push({ position: [-0.1 + slot * 0.055, y, 0.89] });
    for (let digit = 0; digit < 3; digit++)
      inscriptions.push({
        position: [-0.558 + digit * 0.032, y - 0.012, 0.89],
        scale: [digit === 0 ? 0.016 : 0.024, 0.006, 0.005],
      });
    statusDots.push({ position: [-0.606, y + 0.026, 0.893], scale: [0.01, 0.01, 0.007] });
  }
  const bladeLights = instances(new THREE.BoxGeometry(0.048, 0.036, 0.012), ledMaterial, frontLights);
  bladeLights.name = 'Decorative blade light sequence';
  instances(new THREE.BoxGeometry(0.016, 0.052, 0.009), mat('#6a8a7b'), slots);
  instances(new THREE.SphereGeometry(1, 6, 4), brass, statusDots);
  instances(new THREE.BoxGeometry(1, 1, 1), mat('#91a69a'), inscriptions);
  box(root, 0, 1.685, 0.806, 1.65, 0.018, 0.032, C.graphite, 0.005);

  // A subtly inset side panel carries a miniature service fan and wiring.
  box(root, 1.039, 1.13, -0.09, 0.025, 0.84, 1.11, C.stone, 0.027);
  box(root, 1.058, 1.13, -0.09, 0.018, 0.75, 1.0, C.graphite, 0.025);
  const sideVents = [];
  for (let index = 0; index < 9; index++)
    sideVents.push({ position: [1.071, 0.91 + index * 0.047, 0.246], scale: [0.013, 0.018, 0.236] });
  instances(new THREE.BoxGeometry(1, 1, 1), mat('#9bad9d'), sideVents);
  const fan = cylinder(root, 1.079, 1.145, -0.31, 0.245, 0.245, 0.02, C.inset, 40);
  fan.rotation.z = Math.PI / 2;
  const fanRim = ring(root, 1.092, 1.145, -0.31, 0.232, 0.012, brass, 0);
  fanRim.rotation.y = Math.PI / 2;
  const sideRotor = new THREE.Group();
  sideRotor.position.set(1.093, 1.145, -0.31);
  sideRotor.name = 'Right intake rotor';
  root.add(sideRotor);
  animatedRotors.push(sideRotor);
  const fanBlades = [];
  for (let index = 0; index < 7; index++) {
    const angle = (index * Math.PI * 2) / 7;
    fanBlades.push({
      position: [0, Math.cos(angle) * 0.105, Math.sin(angle) * 0.105],
      rotation: [angle + 0.35, 0, 0],
      scale: [0.01, 0.112, 0.053],
    });
  }
  instances(new THREE.BoxGeometry(1, 1, 1), mat('#6b9180'), fanBlades, sideRotor);
  const hub = cylinder(root, 1.105, 1.145, -0.31, 0.052, 0.052, 0.024, C.brass, 16);
  hub.rotation.z = Math.PI / 2;
  for (const z of [-0.53, 0.39])
    for (const y of [0.83, 1.44]) {
      const screw = cylinder(root, 1.089, y, z, 0.019, 0.019, 0.013, C.brass, 8);
      screw.rotation.z = Math.PI / 2;
    }
  tube(
    [
      [1.077, 0.64, 0.5],
      [1.08, 0.72, 0.52],
      [1.08, 1.52, 0.52],
      [1.08, 1.6, 0.4],
      [1.08, 1.6, -0.36],
    ],
    0.013,
    brass,
  );

  // Rear service door, two recessed impellers and a separate connector rail.
  box(root, 0, 1.15, -0.826, 1.72, 1.12, 0.035, C.stone, 0.025);
  box(root, 0, 1.15, -0.848, 1.63, 1.035, 0.018, C.graphite, 0.025);
  const rearScrews = [],
    rearSlots = [],
    rearSockets = [];
  for (const x of [-0.745, 0.745])
    for (const y of [0.72, 1.58])
      rearScrews.push({
        position: [x, y, -0.868],
        rotation: [Math.PI / 2, 0, 0],
        scale: [0.018, 0.01, 0.018],
      });
  instances(new THREE.CylinderGeometry(1, 1, 1, 8), brass, rearScrews);
  for (const x of [-0.405, 0.405]) {
    const housing = cylinder(root, x, 1.265, -0.865, 0.238, 0.238, 0.025, C.inset, 36);
    housing.rotation.x = Math.PI / 2;
    ring(root, x, 1.265, -0.889, 0.221, 0.012, brass, 0);
    const rotor = new THREE.Group();
    rotor.position.set(x, 1.265, -0.893);
    rotor.name = 'Rear intake rotor';
    root.add(rotor);
    animatedRotors.push(rotor);
    const blades = [];
    for (let index = 0; index < 7; index++) {
      const a = (index * Math.PI * 2) / 7;
      blades.push({
        position: [Math.cos(a) * 0.105, Math.sin(a) * 0.105, 0],
        rotation: [0, 0, a + 0.3],
        scale: [0.122, 0.046, 0.01],
      });
    }
    instances(new THREE.BoxGeometry(1, 1, 1), mat('#78988a'), blades, rotor);
    const cap = cylinder(root, x, 1.265, -0.91, 0.042, 0.042, 0.021, brass, 16);
    cap.rotation.x = Math.PI / 2;
    // Sparse protective ribs preserve the view of the actual rotating geometry.
    for (const offset of [-0.12, 0, 0.12])
      rearSlots.push({
        position: [x + offset, 1.265, -0.924],
        scale: [0.008, Math.sqrt(0.21 ** 2 - offset ** 2) * 2, 0.009],
      });
  }
  instances(new THREE.BoxGeometry(1, 1, 1), mat('#9bad9d'), rearSlots);
  box(root, 0, 0.828, -0.875, 1.28, 0.13, 0.025, C.deep, 0.014);
  for (const x of [-0.41, 0, 0.41]) {
    rearSockets.push({ position: [x, 0.828, -0.893], scale: [0.23, 0.08, 0.022] });
  }
  instances(new THREE.BoxGeometry(1, 1, 1), brass, rearSockets);
  const socketMouths = rearSockets.map((socket) => ({
    position: [socket.position[0], 0.828, -0.912],
    scale: [0.16, 0.037, 0.008],
  }));
  instances(new THREE.BoxGeometry(1, 1, 1), mat(C.inset), socketMouths);
  box(root, -0.79, 1.16, -0.876, 0.035, 0.23, 0.033, C.porcelain, 0.012);
  box(root, 0.79, 1.16, -0.876, 0.035, 0.23, 0.033, C.brass, 0.012);
  // The left side is a removable ceramic panel with its own elongated grille.
  box(root, -1.041, 1.13, -0.04, 0.025, 0.84, 1.09, C.stone, 0.025);
  box(root, -1.062, 1.13, -0.04, 0.018, 0.73, 0.96, C.graphite, 0.022);
  const leftVents = [];
  for (let i = 0; i < 11; i++)
    leftVents.push({ position: [-1.078, 1.13, -0.43 + i * 0.077], scale: [0.014, 0.51, 0.025] });
  instances(new THREE.BoxGeometry(1, 1, 1), mat('#a3b7a3'), leftVents);
  box(root, -1.081, 0.83, -0.04, 0.02, 0.025, 0.56, brass, 0.009);

  // A raised chamber podium, narrow seals, and transparent aqua glazing.
  box(root, 0, 1.88, 0, 1.79, 0.075, 1.46, C.deep, 0.028);
  box(root, 0, 1.925, 0, 1.72, 0.016, 1.39, brass, 0.008);
  cylinder(root, 0, 1.951, 0.035, 0.43, 0.45, 0.045, C.graphite, 56);
  cylinder(root, 0, 1.98, 0.035, 0.355, 0.355, 0.018, brass, 56);
  cylinder(root, 0, 1.992, 0.035, 0.287, 0.287, 0.012, C.teal, 48);
  ring(root, 0, 2.004, 0.035, 0.301, 0.009, signal);
  const calibration = [];
  for (let index = 0; index < 16; index++) {
    const angle = (index * Math.PI * 2) / 16;
    calibration.push({
      position: [Math.cos(angle) * 0.385, 1.984, 0.035 + Math.sin(angle) * 0.385],
      rotation: [0, -angle, 0],
      scale: [index % 4 === 0 ? 0.05 : 0.025, 0.004, 0.009],
    });
  }
  instances(new THREE.BoxGeometry(1, 1, 1), brass, calibration);
  for (const y of [1.961, 3.11]) {
    box(root, 0, y, 0.786, 1.81, 0.031, 0.045, C.teal, 0.009);
    box(root, 0.997, y, 0, 0.035, 0.031, 1.54, C.teal, 0.009);
    box(root, -0.997, y, 0, 0.035, 0.031, 1.54, C.teal, 0.009);
  }
  const glazing = [];
  glazing.push(box(root, 0, 2.535, 0.805, 1.83, 1.12, 0.018, glass, 0.007));
  glazing.push(box(root, 1.008, 2.535, 0, 0.018, 1.12, 1.53, glass, 0.007));
  glazing.push(box(root, -1.008, 2.535, 0, 0.018, 1.12, 1.53, glass, 0.007));
  glazing.push(box(root, 0, 2.535, -0.805, 1.83, 1.12, 0.018, glass, 0.007));
  for (const y of [1.961, 3.11]) box(root, 0, y, -0.786, 1.81, 0.031, 0.045, C.teal, 0.009);
  for (const pane of glazing) {
    pane.castShadow = false;
    pane.receiveShadow = false;
    pane.renderOrder = 4;
    pane.name = 'Aqua chamber glazing';
  }
  box(root, -0.87, 2.535, 0.822, 0.013, 1.03, 0.014, '#a4d5c3', 0.005);
  box(root, 0.87, 2.535, 0.822, 0.013, 1.03, 0.014, '#a4d5c3', 0.005);

  // The jewel has a raised table, beveled crown, girdle and pointed pavilion.
  // Facet colors are an artistic material treatment, independent of host state.
  const gemGeometry = new THREE.BufferGeometry(),
    facets = [],
    facetColors = [];
  const levels = [
    { y: -0.43, r: 0 },
    { y: -0.095, r: 0.305 },
    { y: -0.045, r: 0.337 },
    { y: 0.075, r: 0.337 },
    { y: 0.235, r: 0.275 },
    { y: 0.355, r: 0.148 },
  ];
  const sides = 8;
  const shades = ['#1b886b', '#58c5a0', '#218f75', '#a0e2bf', '#47b393', '#288d72', '#67cba5', '#299d7e'];
  const p = (level, index) => {
    const angle = (index / sides) * Math.PI * 2 + Math.PI / 8;
    return [Math.cos(angle) * level.r, level.y, Math.sin(angle) * level.r];
  };
  function facet(a, b, c, face, band) {
    facets.push(...a, ...b, ...c);
    const color = new THREE.Color(shades[(face + band * 3) % shades.length]);
    color.multiplyScalar(band === 1 ? 1.12 : band === 3 ? 0.92 : 1);
    for (let i = 0; i < 3; i++) facetColors.push(color.r, color.g, color.b);
  }
  for (let band = 0; band < levels.length - 1; band++)
    for (let face = 0; face < sides; face++) {
      const a = p(levels[band], face),
        b = p(levels[band], face + 1),
        c = p(levels[band + 1], face + 1),
        d = p(levels[band + 1], face);
      if (band === 0) facet(a, c, d, face, band);
      else {
        facet(a, b, d, face, band);
        facet(b, c, d, face, band);
      }
    }
  for (let face = 0; face < sides; face++)
    facet([0, 0.355, 0], p(levels.at(-1), face), p(levels.at(-1), face + 1), face, 5);
  gemGeometry.setAttribute('position', new THREE.Float32BufferAttribute(facets, 3));
  gemGeometry.setAttribute('color', new THREE.Float32BufferAttribute(facetColors, 3));
  gemGeometry.computeVertexNormals();
  const crystalMaterial = new THREE.MeshStandardMaterial({
    color: '#ffffff',
    vertexColors: true,
    roughness: 0.16,
    metalness: 0.18,
    emissive: '#1a8c68',
    emissiveIntensity: 0.2,
    flatShading: true,
    side: THREE.DoubleSide,
  });
  const crystal = mesh(gemGeometry, crystalMaterial);
  crystal.name = 'Suspended Eden crystal';
  crystal.position.set(0, 2.46, 0.24);
  crystal.rotation.y = 0.22;
  const cutEdges = new THREE.LineSegments(
    new THREE.EdgesGeometry(gemGeometry, 21),
    new THREE.LineBasicMaterial({ color: '#b8efd1', transparent: true, opacity: 0.3 }),
  );
  cutEdges.name = 'Polished facet edges';
  crystal.add(cutEdges);
  cylinder(root, 0, 3.027, 0.24, 0.011, 0.011, 0.245, brass, 10);
  cylinder(root, 0, 2.899, 0.24, 0.046, 0.034, 0.028, brass, 12);
  const halo = new THREE.Group();
  halo.name = 'Jewel gyro assembly';
  halo.position.set(0, 2.87, 0.24);
  root.add(halo);
  ring(halo, 0, 0, 0, 0.475, 0.01, brass);
  ring(halo, 0, -0.013, 0, 0.454, 0.004, signal);
  const haloMarks = [];
  for (let index = 0; index < 6; index++) {
    const a = (index * Math.PI) / 3;
    haloMarks.push({ position: [Math.cos(a) * 0.475, 0, Math.sin(a) * 0.475], scale: [0.018, 0.014, 0.018] });
  }
  instances(new THREE.SphereGeometry(1, 8, 6), brass, haloMarks, halo);
  const innerOrbit = new THREE.Group();
  innerOrbit.position.y = -0.23;
  innerOrbit.rotation.z = -0.33;
  halo.add(innerOrbit);
  ring(innerOrbit, 0, 0, 0, 0.412, 0.005, brass, 1.05);
  const orbitBead = ballAt(0.412, 0, 0, 0.02, signal, innerOrbit);
  function ballAt(x, y, z, r, material, parent) {
    const item = mesh(new THREE.SphereGeometry(r, 10, 7), material, parent);
    item.position.set(x, y, z);
    return item;
  }
  // A soft translucent lens provides an inner highlight without a screen-space glow pass.
  const lensMaterial = new THREE.MeshBasicMaterial({
    color: '#99e5c4',
    transparent: true,
    opacity: 0.15,
    depthWrite: false,
    side: THREE.DoubleSide,
  });
  const floorLens = cylinder(root, 0, 2.009, 0.035, 0.261, 0.261, 0.006, lensMaterial, 48);
  floorLens.castShadow = false;
  floorLens.renderOrder = 3;

  // The upper cornice carries fine vents, corner fasteners and drawn lettering.
  box(root, 0, 3.225, 0, 2.2, 0.17, 1.93, satin, 0.055);
  box(root, 0, 3.331, 0, 2.045, 0.045, 1.77, C.graphite, 0.022);
  box(root, 0, 3.385, 0, 1.96, 0.065, 1.68, C.porcelain, 0.026);
  box(root, 0, 3.427, 0, 1.74, 0.022, 1.45, C.stone, 0.012);
  const roofLouvres = new THREE.Group();
  roofLouvres.position.set(0, 3.447, -0.1);
  roofLouvres.name = 'Ceramic crown cooling louvres';
  root.add(roofLouvres);
  const topVents = [];
  for (let index = 0; index < 12; index++)
    topVents.push({ position: [-0.62 + index * 0.112, 0, 0], scale: [0.035, 0.007, 0.57] });
  instances(new THREE.BoxGeometry(1, 1, 1), mat('#658477'), topVents, roofLouvres);
  for (const x of [-0.89, 0.89])
    for (const z of [-0.72, 0.72]) {
      cylinder(root, x, 3.437, z, 0.024, 0.024, 0.019, brass, 12);
    }
  box(root, 0.79, 3.225, 0.978, 0.19, 0.044, 0.014, C.graphite, 0.01);
  box(root, 0.81, 3.225, 0.989, 0.085, 0.014, 0.012, signal, 0.004);
  const text = new THREE.Group();
  text.position.set(-0.59, 3.194, 0.978);
  root.add(text);
  const glyphs = {
    E: [
      [0, 0, 0, 0.074],
      [0, 0.074, 0.044, 0.074],
      [0, 0.037, 0.035, 0.037],
      [0, 0, 0.044, 0],
    ],
    D: [
      [0, 0, 0, 0.074],
      [0, 0.074, 0.031, 0.074],
      [0.031, 0.074, 0.048, 0.057],
      [0.048, 0.057, 0.048, 0.017],
      [0.048, 0.017, 0.031, 0],
      [0.031, 0, 0, 0],
    ],
    N: [
      [0, 0, 0, 0.074],
      [0, 0.074, 0.046, 0],
      [0.046, 0, 0.046, 0.074],
    ],
  };
  const lettering = [];
  [...'EDEN'].forEach((character, index) =>
    glyphs[character].forEach(([x1, y1, x2, y2]) => {
      const dx = x2 - x1,
        dy = y2 - y1;
      lettering.push({
        position: [index * 0.075 + (x1 + x2) / 2, (y1 + y2) / 2, 0],
        rotation: [0, 0, Math.atan2(dy, dx)],
        scale: [Math.hypot(dx, dy), 0.006, 0.008],
      });
    }),
  );
  instances(new THREE.BoxGeometry(1, 1, 1), mat(C.graphite), lettering, text);
  box(root, -0.735, 3.225, 0.978, 0.009, 0.071, 0.009, brass, 0.002);

  // Botanical details use two real curved stems and a batch of shaped leaflets.
  cylinder(root, -0.97, 0.545, 0.82, 0.133, 0.105, 0.16, C.porcelain, 24);
  cylinder(root, -0.97, 0.627, 0.82, 0.135, 0.135, 0.018, brass, 24);
  cylinder(root, -0.97, 0.638, 0.82, 0.111, 0.111, 0.012, '#3b4e39', 24);
  const firstStem = [
    [-0.97, 0.64, 0.82],
    [-1.055, 0.9, 0.89],
    [-1.04, 1.26, 0.91],
    [-1.075, 1.62, 0.86],
    [-0.98, 1.95, 0.84],
    [-1.03, 2.28, 0.82],
  ];
  const secondStem = [
    [1.03, 0.48, 0.52],
    [1.07, 0.75, 0.49],
    [1.075, 1.12, 0.56],
    [1.065, 1.49, 0.62],
    [1.05, 1.83, 0.57],
    [1.06, 2.13, 0.53],
  ];
  tube(firstStem, 0.012, stemMaterial);
  tube(secondStem, 0.01, stemMaterial);
  const leafShape = new THREE.Shape();
  leafShape.moveTo(0, 0);
  leafShape.bezierCurveTo(-0.081, 0.055, -0.075, 0.145, 0, 0.22);
  leafShape.bezierCurveTo(0.075, 0.145, 0.081, 0.055, 0, 0);
  const leafGeometry = new THREE.ExtrudeGeometry(leafShape, {
    depth: 0.006,
    bevelEnabled: true,
    bevelSegments: 1,
    steps: 1,
    bevelSize: 0.004,
    bevelThickness: 0.003,
    curveSegments: 6,
  });
  const leafTransforms = [];
  firstStem.slice(1).forEach(([x, y, z], index) => {
    leafTransforms.push({
      position: [x, y - 0.07, z + 0.008],
      rotation: [-0.16, index % 2 ? 0.28 : -0.24, index % 2 ? 0.75 : -0.7],
      scale: [0.82, 0.82, 0.82],
      color: index % 2 ? C.moss : C.green,
    });
    leafTransforms.push({
      position: [x, y - 0.16, z + 0.022],
      rotation: [0.12, index % 2 ? -0.25 : 0.16, index % 2 ? -0.9 : 0.75],
      scale: [0.65, 0.65, 0.65],
      color: index % 3 ? C.green : '#8ca578',
    });
  });
  secondStem.slice(1).forEach(([x, y, z], index) => {
    leafTransforms.push({
      position: [x + 0.008, y - 0.06, z],
      rotation: [0, Math.PI / 2, index % 2 ? 0.75 : -0.65],
      scale: [0.69, 0.75, 0.69],
      color: index % 2 ? C.moss : C.green,
    });
    if (index < 3)
      leafTransforms.push({
        position: [x + 0.014, y - 0.15, z + 0.035],
        rotation: [0.35, Math.PI / 2 + 0.24, -0.45],
        scale: [0.55, 0.65, 0.55],
        color: C.moss,
      });
  });
  instances(
    leafGeometry,
    new THREE.MeshStandardMaterial({ color: '#ffffff', roughness: 0.89, side: THREE.DoubleSide }),
    leafTransforms,
  );

  // A small leaf crest finishes the silhouette without adding another tall spire.
  const crest = mesh(leafGeometry, mat('#3f8265'));
  crest.name = 'Crown leaf';
  crest.position.set(-0.01, 3.445, 0.54);
  crest.rotation.set(0.16, 0.3, -0.48);
  crest.scale.set(0.55, 0.55, 0.55);
  const crestSide = mesh(leafGeometry, mat('#76a48a'));
  crestSide.name = 'Crown companion leaf';
  crestSide.position.set(0.03, 3.445, 0.54);
  crestSide.rotation.set(0.25, -0.3, 0.55);
  crestSide.scale.set(0.4, 0.43, 0.4);
  const chamberLight = new THREE.PointLight('#8be4c6', 0.38, 1.65, 2);
  chamberLight.position.set(0, 2.44, 0.2);
  root.add(chamberLight);
  let lastTime = null,
    response = 0;
  const ledColor = new THREE.Color(),
    restLed = new THREE.Color('#67a691'),
    litLed = new THREE.Color('#c0f1cb'),
    blueLed = new THREE.Color('#88c9d6');
  const intakePhases = [0, 0.8, 1.7];
  root.userData.tick = (timeSeconds, activeAmount = 0) => {
    const t = Number.isFinite(timeSeconds) ? timeSeconds : 0;
    const dt = lastTime === null ? 1 / 60 : Math.min(0.1, Math.max(0, t - lastTime));
    lastTime = t;
    const desired = Number.isFinite(activeAmount) ? Math.max(0, Math.min(1, activeAmount)) : 0;
    response += (desired - response) * (1 - Math.exp(-dt * 7));
    crystal.rotation.y = 0.22 + t * 0.145 + response * 0.16;
    crystal.position.y = 2.46 + Math.sin(t * 0.85) * 0.012 + response * 0.025;
    crystal.rotation.z = Math.sin(t * 0.51) * 0.014;
    halo.rotation.y = t * 0.085;
    halo.rotation.x = Math.sin(t * 0.4) * 0.025 + response * 0.075;
    innerOrbit.rotation.y = -t * 0.13;
    innerOrbit.rotation.z = -0.33 + Math.sin(t * 0.43) * 0.055;
    const beadAngle = t * 0.25;
    orbitBead.position.set(
      Math.cos(beadAngle) * 0.412,
      Math.sin(beadAngle) * 0.412 * Math.cos(1.05),
      Math.sin(beadAngle) * 0.412 * Math.sin(1.05),
    );
    animatedRotors.forEach((rotor, index) => {
      const spin = t * (2.45 + index * 0.17) + intakePhases[index] + response * 0.7;
      if (index === 0) rotor.rotation.x = spin;
      else rotor.rotation.z = index % 2 ? spin : -spin;
    });
    roofLouvres.position.y = 3.447 + response * 0.032;
    roofLouvres.rotation.x = Math.sin(t * 0.6) * 0.006 + response * 0.1;
    crest.rotation.z = -0.48 + Math.sin(t * 0.7) * 0.035 + response * 0.05;
    crestSide.rotation.z = 0.55 + Math.sin(t * 0.7 + 0.7) * 0.025;
    for (let i = 0; i < 6; i++) {
      const cycle = (t * 0.38 + i / 6) % 1;
      const gleam = Math.max(0, 1 - Math.abs(cycle - 0.5) * 7);
      ledColor.copy(restLed).lerp(litLed, Math.min(1, 0.22 + gleam * 0.65 + response * 0.15));
      if (i === 5) ledColor.lerp(blueLed, 0.38);
      bladeLights.setColorAt(i, ledColor);
    }
    bladeLights.instanceColor.needsUpdate = true;
    chamberLight.intensity = 0.38 + Math.sin(t * 0.8) * 0.025 + response * 0.15;
    crystalMaterial.emissiveIntensity = 0.2 + Math.sin(t * 0.8) * 0.015 + response * 0.07;
    cutEdges.material.opacity = 0.26 + response * 0.16;
  };
  root.userData.animatedParts = [
    crystal,
    halo,
    bladeLights,
    roofLouvres,
    crest,
    crestSide,
    ...animatedRotors,
  ];
  root.userData.decorativeAnimations = true;
  root.userData.role = 'coordinator';
  root.userData.model = 'Eden Control architectural miniature';
  let count = 0;
  root.traverse((item) => {
    if (item.isMesh) count++;
  });
  root.userData.meshCount = count;
  return root;
}
