// Isolated policy examples. No browser, command execution or provider calls.
import assert from 'node:assert/strict';
import { propose, contextFor, recommendations } from './static/response.js';

globalThis.window = { Eden: { escape: (s) => s.replaceAll('<', '&lt;') } };
const at = 1800000000;
const policy = { allowed: true, watch: [5, 30, 1, 3, 15, 5, 1], high: [15, 150, 3, 8, 60, 20, 1] };
const host = {
  id: 'coordinator',
  system_name: 'Ubuntu',
  health: 'healthy',
  at,
  fleet: { at, complete: true, containers: [{ label: 'proxy-nginx-web' }] },
};
const events = {
  at,
  state: 'live',
  coverage: [2, 3, 2, 3],
  counts: [25, 31, 1, 0, 16, 6, 0],
  limited: false,
};
const run = (row = {}, details = {}, preview = null) =>
  propose({ ...host, ...details }, { ...events, ...row }, policy, preview, at);
const high = run();
assert.match(high.context, /Coordinator · Ubuntu · Docker/);
assert.equal(high.hold, true);
assert.equal(high.early, true);
assert.equal(high.ideas[0].id, 0);
assert.equal(high.ideas[0].cooldown, true);
assert.match(high.ideas.find((v) => v.id === 1).adjust, /Docker/);
assert.match(high.ideas.find((v) => v.id === 5).adjust, /dry_run/);
assert.match(high.ideas.find((v) => v.id === 4).check, /NGINX/);
assert.match(high.ideas.find((v) => v.id === 2).check, /jail name/);
assert.equal(run({ counts: [17, 33, 0, 0, 0, 0, 0] }).ideas[0].cooldown, false);
assert.equal(run({ coverage: [3, 3, 0, 0] }).ideas[0].cooldown, false);
assert.deepEqual(
  run({ coverage: [3, 3, 0, 0] }).ideas.map((i) => i.id),
  [0, 1],
);
assert.equal(run({ counts: [16, 33, 4, 8, 0, 0, 0] }).ideas[0].id, 3);
const critical = run({ counts: [30, 150, 12, 22, 400, 4, 1] });
assert.equal(critical.ideas[0].id, 6);
assert.ok(!critical.ideas.some((i) => i.id === 0 || i.cooldown));
assert.ok(!run({ counts: [0, 999, 0, 0, 61, 24, 0] }).hold);
assert.equal(run({ counts: [0, 0, 0, 0, 0, 0, 0] }).ideas.length, 0);
for (const state of ['off', 'unreadable', 'unconfirmed', 'unsupported', 'stale', 'waiting', 'unavailable']) {
  const plan = run({ state });
  assert.equal(plan.ideas.length, 0);
  assert.ok(!plan.hold && !plan.early);
}
for (const stamp of [at - 26, at + 6, 0]) assert.equal(run({ at: stamp }).ideas.length, 0);
const incomplete = run({ limited: true });
assert.ok(!incomplete.hold && !incomplete.early);
assert.doesNotMatch(recommendations(incomplete, null, true), /Adjustment|Administrator review/);
for (const level of ['watch', 'high', 'critical']) {
  const plan = run({ state: 'off', counts: null, coverage: undefined }, {}, { level });
  assert.equal(plan.ideas.length, 1);
  assert.ok(!plan.early && !plan.hold && !plan.ideas[0].cooldown);
  assert.match(plan.ideas[0].reason, /Illustration/);
}
const hardware = {
  ...host,
  id: 'server-sample-b',
  vendor: 'hardware',
  system: { family: 'Linux', distribution: 'raspbian' },
  fleet: { at, containers: [{ engine: 'podman', label: 'Caddy' }] },
};
const hardwarePlan = run({}, hardware);
assert.match(hardwarePlan.ideas[0].check, /local console/);
assert.match(hardwarePlan.ideas.find((v) => v.id === 1).adjust, /Podman/);
assert.match(hardwarePlan.ideas.find((v) => v.id === 1).check, /router/);
assert.match(hardwarePlan.ideas.find((v) => v.id === 5).check, /Caddy/);
for (const vendor of ['hetzner', 'digitalocean', 'vultr']) {
  const plan = run({}, { ...hardware, system: { family: 'Linux', distribution: 'debian' }, vendor });
  assert.ok(plan.ideas[0].check.toLowerCase().includes(vendor));
}
const old = run({}, { ...host, at: at - 901 });
assert.match(old.context, /out of date/);
assert.doesNotMatch(old.context, /Ubuntu|Docker/);
assert.ok(!old.ideas[0].cooldown);
assert.ok(!contextFor({ ...hardware, source: 'offline' }, at).linux);
assert.ok(!run({}, { ...hardware, system: { family: 'Windows', distribution: 'windows' } }).ideas[0].cooldown);
const escaped = run({}, { ...hardware, system: { distribution: '<img onerror=1>' } });
assert.doesNotMatch(recommendations(escaped, null, false), /<img/);
console.log(
  'All seven signals, simulated previews, SSH safeguards, platform hints, providers, gaps and isolation passed.',
);
