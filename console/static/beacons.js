// An instanced roof fixture. The three lenses repeat host severity, leaving
// workload health LEDs independent. The chassis owns the instance transforms.
export function beaconGeometry(T, kind) {
  const box = kind === 'container',
    hub = kind === 'hub',
    roof = box ? 1.046 : hub ? 0.225 : 0.801,
    z = box ? 0.206 : hub ? 0 : 0.103;
  const positions = [],
    normals = [],
    parts = [],
    indices = [];
  function add(shape, x, y, depth, part) {
    const offset = parts.length;
    const { position, normal } = shape.attributes;
    for (let i = 0; i < position.count; i++) {
      positions.push(x + position.getX(i), y + position.getY(i), depth + position.getZ(i));
      normals.push(normal.getX(i), normal.getY(i), normal.getZ(i));
      parts.push(part);
    }
    for (const i of shape.index.array) indices.push(offset + i);
    shape.dispose();
  }
  // Numbers below zero identify the dark surround, brass lip and light pipe.
  if (box) {
    add(new T.BoxGeometry(0.7, 0.037, 0.725), 0, roof - 0.063, 0, -1);
  } else {
    add(new T.CylinderGeometry(0.286, 0.286, 0.034, 24), 0, roof - (hub ? 0.025 : 0.029), 0, -1);
  }
  add(new T.BoxGeometry(0.433, 0.037, 0.157), 0, roof + 0.012, z, -3);
  add(new T.BoxGeometry(0.418, 0.012, 0.146), 0, roof + 0.036, z, -2);
  for (let i = -1; i <= 1; i++) {
    const x = i * 0.133;
    add(new T.CylinderGeometry(0.063, 0.067, 0.019, 12), x, roof + 0.05, z, -3);
    add(new T.CylinderGeometry(0.05, 0.056, 0.068, 12, 2, true), x, roof + 0.094, z, i + 1);
    add(new T.CylinderGeometry(0.031, 0.05, 0.018, 12), x, roof + 0.137, z, i + 1);
  }
  const geometry = new T.BufferGeometry();
  geometry.setAttribute('position', new T.Float32BufferAttribute(positions, 3));
  geometry.setAttribute('normal', new T.Float32BufferAttribute(normals, 3));
  geometry.setAttribute('part', new T.Float32BufferAttribute(parts, 1));
  geometry.setIndex(indices);
  return geometry;
}

export function beaconMaterial(T) {
  return new T.ShaderMaterial({
    toneMapped: false,
    uniforms: {
      tint: { value: new T.Color() },
      severity: { value: 0 },
      phase: { value: -1 },
    },
    vertexShader: `
      attribute float part;
      uniform vec3 tint;
      uniform float severity;
      uniform float phase;
      varying vec3 vPaint;
      void main() {
        float shade = 0.72 + dot(normal, vec3(-0.15, 0.27, 0.18));
        float angle = phase < 0.0 ? 1.85 : phase - part * 1.55;
        float pulse = phase < 0.0 ? 0.82 : 0.5 + 0.5 * cos(angle);
        bool middle = abs(part - 1.0) < 0.5;
        bool lit = severity > 2.5 || (severity > 1.5 ? !middle : middle);
        if (part < -2.5 || (part > -0.5 && !lit)) {
          vPaint = vec3(0.026, 0.067, 0.063) * shade;
        } else if (part < -1.5) {
          vPaint = vec3(0.69, 0.46, 0.22) * shade;
        } else if (part < -0.5) {
          vPaint = tint * (severity < 1.5 ? 0.63 : 0.8 + 0.65 * pulse) * shade;
        } else {
          float glint = max(0.0, dot(normal.xz, vec2(cos(angle), sin(angle))));
          float core = smoothstep(0.82, 1.0, normal.y);
          vPaint = tint * (1.1 + pulse * 0.65) +
            vec3(1.0, 0.86, 0.53) * (0.78 * core + 0.38 * pow(glint, 6.0)) * pulse;
        }
        gl_Position = projectionMatrix * modelViewMatrix * instanceMatrix * vec4(position, 1.0);
      }`,
    fragmentShader: `
      varying vec3 vPaint;
      void main() {
        gl_FragColor = vec4(vPaint, 1.0);
        #include <colorspace_fragment>
      }`,
  });
}
