// Run with Node 26. No browser, hosts or network access required.
import assert from 'node:assert/strict';
import { arrange, connections, topology } from './static/topology.js';

const radians = (degrees) => (degrees * Math.PI) / 180;
const tilt = radians(31),
  heading = radians(30);
const single = topology({ hosts: [] });
assert.equal(single.hosts.length, 0);
assert.equal(single.workloads.size, 0);

for (let count = 1; count <= 17; count++) {
  const hosts = Array.from({ length: count }, (_, i) => ({
    id: 's' + i,
    hostname: 'Server ' + i,
    fleet: {
      containers: Array.from({ length: 128 }, (_, j) => ({
        id: 'r' + j,
        instance: 'c' + j,
        label: 'Workload ' + j,
      })),
    },
  }));
  const map = topology({ hosts });
  assert.equal(map.islands.length, count);
  assert.equal(map.workloads.size, count * 128);
  for (const portrait of [true, false]) {
    const layout = arrange(map, portrait);
    const decks = [];
    for (const [id, p] of layout.points) {
      const node = map.nodes.get(id);
      const { x, y, scale } = p;
      assert.ok(Math.abs(x) < layout.w / 2 && Math.abs(y) < layout.h / 2);
      // A camera-plane vertical unit spans 1/sin(tilt) on the ground.
      const depth = y / Math.sin(tilt);
      const deck = {
        id,
        x: x * Math.cos(heading) + depth * Math.sin(heading),
        z: depth * Math.cos(heading) - x * Math.sin(heading),
        w: node.w * scale,
        d: node.d * scale,
      };
      for (const other of decks) {
        assert(
          Math.abs(deck.x - other.x) > (deck.w + other.w) / 2 ||
            Math.abs(deck.z - other.z) > (deck.d + other.d) / 2,
          'Overlapping islands ' + id + ' and ' + other.id,
        );
      }
      decks.push(deck);
    }
    assert.equal(decks.length, count + 4);
  }
  if (count === 1) continue;
  const report = {
    schema: 'eden.connections/v1',
    state: 'sampled',
    at: 10,
    ttl: 45,
    coverage: hosts.map((h) => ({ host: h.id, state: 'observed' })),
    links: [{ a: { host: 's0', instance: 'c32' }, b: { host: 's1', instance: 'c32' }, count: 5 }],
    networks: [{ host: 's1', instances: ['c32', 'c33'] }],
  };
  const live = connections(map, report, 10);
  assert.deepEqual(
    [...live.peers('box:s1:r32')],
    [
      ['box:s0:r32', 5],
      ['box:s1:r33', 0],
    ],
  );
  assert.equal(live.routes().length, 1);
  assert.equal(connections(map, report, 55).routes('box:s1:r32').length, 0);
  hosts[1].source = 'offline';
  assert.equal(connections(topology({ hosts }), report, 10).routes().length, 0);
}
console.log(
  'Topology passed through 17 islands, 2,176 workloads, duplicate IDs, expiry and offline transitions.',
);
