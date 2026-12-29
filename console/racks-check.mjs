// Exercise the real model geometry and animation buffers without WebGL or servers.
import assert from 'node:assert/strict';
import * as T from './static/three.module.js';
import { kit } from './static/world.js';
import { createRacks } from './static/racks.js';

const rows = Array.from({ length: 128 }, (_, i) => ({
  id: 'item-' + i,
  label: 'Sample ' + i,
  kind: i % 3 === 0 ? 'service' : 'container',
  health: 'healthy',
}));
const lit = (rack) =>
  rack.group.children.filter((child) => child.visible && child.name.endsWith('host warning'));
const by = (rack, name) => rack.group.getObjectByName(name);
const warning = { level: 'high', color: '#e35332' };
const make = (name) => createRacks(T, kit, 'box:' + name + ':');
const islands = Array.from({ length: 17 }, (_, i) => make('server-' + i));
const [a, b] = islands;
a.alarm(warning);
assert.equal(lit(a).length, 1);
assert.equal(lit(b).length, 0);
for (const rack of islands) rack.update(rows);
assert.equal(lit(a).length, 2);
assert.equal(lit(b).length, 0);
assert.equal(
  lit(a).reduce((n, m) => n + m.count, 0),
  128,
);
assert.equal(by(a, 'service · porcelain chassis').geometry, by(b, 'service · porcelain chassis').geometry);
const chassis = by(a, 'container · porcelain chassis');
const lamps = by(a, 'container · observed health');
const fixture = by(a, 'container · host warning');
assert.equal(fixture.instanceMatrix, chassis.instanceMatrix);
assert.equal(fixture.castShadow, false);
assert.ok(fixture.userData.decoration);
assert.ok(fixture.frustumCulled && fixture.boundingSphere.radius > 2);
const health = lamps.instanceColor.array.slice();
for (const [i, level] of ['watch', 'high', 'critical'].entries()) {
  a.alarm({ ...warning, level });
  assert.equal(fixture.material.uniforms.severity.value, i + 1);
  assert.equal(fixture, by(a, 'container · host warning'));
  assert.deepEqual(lamps.instanceColor.array, health);
}
const before = [chassis, lamps].map((m) => m.instanceMatrix.version);
for (let frame = 1; frame <= 60; frame++) for (const rack of islands) rack.tick(frame / 30, '', 1 / 30);
assert.deepEqual(
  [chassis, lamps].map((m) => m.instanceMatrix.version),
  before,
);
assert.ok(fixture.material.uniforms.phase.value > 0);
a.tick(2, 'box:server-0:item-1', 1, false);
assert.equal(fixture.material.uniforms.phase.value, -1);
assert.ok(chassis.instanceMatrix.version > before[0]);
assert.ok(a.locate('box:server-0:item-1').position.y > 0);
assert.equal(b.locate('box:server-1:item-1').position.y, 0);
assert.equal(a.update(rows), false);
assert.equal(b.update(rows), false);
for (const count of [1, 6, 12, 0, 128]) {
  a.update(rows.slice(0, count));
  assert.equal(
    lit(a).reduce((n, m) => n + m.count, 0),
    count || 1,
  );
  assert.ok(lit(a).length <= 2);
}
a.alarm(null);
assert.equal(lit(a).length, 0);
a.update([]);
assert.equal(lit(a).length, 0);
for (const rack of islands) {
  rack.dispose();
  assert.equal(rack.group.children.length, 0);
}
console.log(
  '17 islands, 2,176 workloads, 60 frames. Stable chassis buffers, bounded batches, isolation, selection, motion and disposal passed.',
);
