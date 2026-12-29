// Deterministic monitor timing. No console, servers, live accounts or graphics.
import assert from 'node:assert/strict';
import { mock } from 'node:test';
import { createThreats } from './static/threats.js';

mock.timers.enable({ apis: ['Date', 'setTimeout'], now: 1800000000000 });
const requests = [],
  paints = [],
  handlers = {};
globalThis.document = new EventTarget();
globalThis.window = {
  Eden: { escape: String },
  edenApi: {
    threats(payload, history, signal) {
      const { promise, resolve, reject } = Promise.withResolvers();
      requests.push({ payload, history, signal, resolve });
      signal.addEventListener('abort', () => reject(new Error('aborted')));
      return promise;
    },
  },
};
const h = { id: 'server-sample-a', hostname: 'Sample A' };
const button = { dataset: {}, setAttribute() {} };
const inspector = {
  addEventListener(name, fn) {
    handlers[name] = fn;
  },
  querySelector() {
    return null;
  },
  querySelectorAll() {
    return [];
  },
  contains() {
    return false;
  },
  replaceChildren() {
    this.innerHTML = '';
  },
};
const click = (guard) => handlers.click({ target: { closest: () => ({ dataset: { guard } }) } });
let active = '';
const api = createThreats({
  button,
  inspector,
  hosts: () => [h],
  active: () => active,
  select: (id) => {
    active = id;
  },
  paint: (m) => paints.push(m.get(h.id)),
});
const visibility = (hidden) => {
  document.hidden = hidden;
  document.dispatchEvent(new Event('visibilitychange'));
};
const advance = async (ms) => {
  mock.timers.tick(ms);
  await Promise.resolve();
};
const deliver = async (level = 'high', age = 0) => {
  const at = Math.floor(Date.now() / 1000);
  requests.at(-1).resolve({
    at,
    allowed: true,
    watch: [5, 30, 1, 3, 15, 5, 1],
    high: [15, 150, 3, 8, 60, 20, 1],
    hosts: {
      [h.id]:
        level === 'off'
          ? { state: 'off', level: 'unknown' }
          : { at: at - age, state: 'live', level, coverage: [2, 3, 0, 3], counts: [20, 0, 0, 0, 0, 0, 0] },
    },
  });
  await Promise.resolve();
};
try {
  assert.equal(requests[0].history, '');
  await deliver('high', 22);
  assert.equal(paints.at(-1).level, 'high');
  await advance(2500);
  assert.equal(requests.length, 2);
  await advance(501);
  assert.equal(paints.at(-1), undefined, 'expire before the stalled fetch completes');
  assert.equal(button.dataset.risk, 'lost');
  await advance(6499);
  assert.ok(requests.at(-1).signal.aborted);
  await advance(2500);
  await deliver();
  assert.equal(paints.at(-1).level, 'high');
  const changes = paints.length;
  await advance(2500);
  await deliver();
  assert.equal(paints.length, changes, 'unchanged risk should not repaint the scene');
  await advance(2500);
  await deliver('high', -6);
  assert.equal(paints.at(-1), undefined, 'reject future samples');
  await advance(2500);
  await deliver();
  await advance(2500);
  await deliver('nonsense');
  assert.equal(paints.at(-1), undefined, 'reject invalid readings');
  await advance(2500);
  await deliver();
  await advance(2500);
  visibility(true);
  assert.equal(paints.at(-1), undefined);
  assert.ok(requests.at(-1).signal.aborted);
  const hiddenCount = requests.length;
  await advance(60000);
  assert.equal(requests.length, hiddenCount);
  visibility(false);
  await deliver('off');
  await advance(14999);
  assert.equal(requests.length, hiddenCount + 1, 'back off while off');
  api.open(h.id);
  assert.equal(requests.at(-1).history, h.id);
  await deliver('off');
  click('test-high');
  assert.equal(paints.at(-1).preview, true);
  assert.equal(button.dataset.risk, 'unknown');
  for (let i = 0; i < 8; i++) {
    await advance(2500);
    await deliver('off');
  }
  assert.equal(paints.at(-1), undefined, 'light test should time out');
  click('test-critical');
  await advance(2500);
  await deliver();
  assert.equal(paints.at(-1).level, 'high', 'live observations supersede any preview');
  assert.equal(paints.at(-1).preview, undefined);
  assert.ok(
    requests.every((r) => !r.payload),
    'light tests only use GET',
  );
  console.log(
    'Freshness, stalled fetch, future and malformed readings, idle, visibility, preview expiry and live override passed.',
  );
} finally {
  mock.timers.reset();
}
