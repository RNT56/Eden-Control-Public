/*
 * Run from an Eden-Control checkout with the pinned Playwright and Chromium.
 * node benchmarks/flat.cjs [absolute_path_to_playwright]
 * The page only receives in-memory test responses and the checkout's static files.
 * No server, operator state, credentials or live host observations are used.
 */
const path = require('node:path');
const assert = require('node:assert/strict');
const { chromium } = require(
  path.resolve(process.argv.slice(2).find((arg) => !arg.startsWith('--')) || 'pilot/node_modules/playwright'),
);
const assets = path.resolve('console/static');
const origin = 'http://127.0.0.1:18097';
const now = () => Math.floor(Date.now() / 1000);
function state(n) {
  const host = {
    id: 'coordinator',
    coordinator: true,
    hostname: 'Test machine',
    health: 'healthy',
    at: now(),
    samples: [],
    incidents: [],
    fleet: { at: now(), containers: [] },
  };
  return {
    version: n,
    host,
    hosts: [host],
    catalog: { projects: {} },
    control: { missions: [] },
    sync: { state: 'unavailable', coordinator: 'unavailable', message: 'Latest refresh failed', at: now() },
  };
}
async function run() {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({
      offline: true,
      reducedMotion: 'reduce',
      viewport: { width: 1320, height: 840 },
    });
    const errors = [];
    let reads = 0,
      release,
      started;
    const held = new Promise((resolve) => {
      release = resolve;
    });
    const waiting = new Promise((resolve) => {
      started = resolve;
    });
    page.on('pageerror', (e) => errors.push(e.message));
    await page.addInitScript(() => {
      const native = HTMLCanvasElement.prototype.getContext;
      HTMLCanvasElement.prototype.getContext = function (name, ...args) {
        return /webgl/i.test(name) ? null : native.call(this, name, ...args);
      };
    });
    await page.route('**/*', async (route) => {
      const req = route.request(),
        url = new URL(req.url());
      const key = url.pathname;
      if (url.origin === origin && req.method() === 'GET') {
        if (key === '/') return route.fulfill({ path: path.join(assets, 'index.html') });
        if (/^\/static\/[A-Za-z0-9._-]+\.(js|css)$/.test(key))
          return route.fulfill({ path: path.join(assets, path.basename(key)) });
        if (key === '/api/session') return route.fulfill({ json: {} });
        if (key === '/api/state') {
          const number = ++reads;
          const snapshot = state(number);
          if (number === 2) {
            started();
            await held;
          }
          if (number === 4) {
            await new Promise((resolve) => setTimeout(resolve, 500));
            return route.fulfill({ json: snapshot });
          }
          if (number >= 5) snapshot.sync = { state: 'current', coordinator: 'current', at: now() };
          return route.fulfill({ json: snapshot });
        }
        if (key === '/api/connections') return route.fulfill({ json: { state: 'disabled' } });
        if (key === '/api/servers') return route.fulfill({ json: { enabled: false } });
        if (key === '/api/threats')
          return route.fulfill({
            json: {
              allowed: false,
              at: now(),
              hosts: {},
              watch: [5, 30, 1, 3, 15, 5, 1],
              high: [15, 150, 3, 8, 60, 20, 1],
            },
          });
      }
      errors.push('Unexpected request: ' + req.method() + ' ' + key);
      return route.abort();
    });
    await page.goto(origin);
    await page.waitForFunction(() => window.Eden?.state && document.querySelector('#world-loading').hidden);
    const indicators = await page.evaluate(() => ({
      sync: window.Eden.state.sync.state,
      lastObservationHealth: window.Eden.state.host.health,
      picker: document.querySelector('#world-status').textContent.trim(),
      pickerSignal: document.querySelector('#world-status i')?.className,
      hasFailureMessage: document.body.innerText.includes(window.Eden.state.sync.message),
    }));
    await page.evaluate(() => {
      window.firstRefresh = window.Eden.refresh({ quiet: true });
    });
    await waiting;
    await page.evaluate(() => {
      window.requestedRefresh = window.Eden.refresh();
    });
    release();
    await page.evaluate(async () => {
      await Promise.all([window.firstRefresh, window.requestedRefresh]);
    });
    const overlap = {
      requestedAfterInitialLoad: 2,
      additionalStateReads: reads - 1,
      lastResponseNumber: await page.evaluate(() => window.Eden.state.version),
    };
    const recovered = await page.evaluate(async () => {
      const timeout = AbortSignal.timeout;
      AbortSignal.timeout = (ms) => timeout(ms === 15000 ? 80 : ms);
      try {
        await window.Eden.refresh({ quiet: true });
        const failed = window.Eden.state.readFailed && !document.querySelector('#refresh-notice').hidden;
        await window.Eden.refresh({ quiet: true });
        await new Promise((resolve) => setTimeout(resolve, 550));
        return (
          failed &&
          !window.Eden.state.readFailed &&
          window.Eden.state.version === 5 &&
          document.querySelector('#refresh-notice').hidden
        );
      } finally {
        AbortSignal.timeout = timeout;
      }
    });
    assert.equal(recovered, true);
    const timings = await page.evaluate(() => {
      const initial = window.Eden.state;
      const hosts = Array.from({ length: 16 }, (_, i) => ({
        ...initial.host,
        id: 'server-' + i,
        hostname: 'Fictional ' + i,
        coordinator: false,
        system_name: 'Linux',
        source: 'offline',
        fleet: {
          at: initial.host.at,
          containers: Array.from({ length: 128 }, (_, j) => ({
            id: 'w' + j,
            instance: 'id' + j,
            label: 'Workload ' + j,
            health: 'healthy',
            kind: j % 2 === 0 ? 'container' : 'service',
            status: 'running',
            project: 'demo',
          })),
        },
      }));
      const model = { ...initial, hosts, host: hosts[0] };
      const atlas = document.querySelector('#atlas');
      const dispatch = () => {
        const start = performance.now();
        document.dispatchEvent(new CustomEvent('eden-state', { detail: model }));
        document.body.getBoundingClientRect();
        return performance.now() - start;
      };
      dispatch();
      const workloadCount = atlas.querySelectorAll('[data-box]').length;
      const before = [...atlas.querySelectorAll('[data-box]')];
      const byId = (id) => atlas.querySelector('[data-box="' + id + '"]');
      const dot = (id) => byId(id).querySelector('.atlas-squash > circle').getAttribute('fill');
      const first = 'box:server-0:w0',
        other = 'box:server-1:w0';
      byId(other).focus({ preventScroll: true });
      const same = [],
        delta = [];
      for (let i = 0; i < 17; i++) {
        const usual = dispatch();
        hosts[0].fleet.containers[0].health = i % 2 === 0 ? 'unhealthy' : 'healthy';
        const changed = dispatch();
        if (dot(first) !== (i % 2 === 0 ? '#ffb261' : '#9df4bb') || dot(other) !== '#9df4bb')
          throw new Error('Workload colors diverged from the observation');
        if (i >= 2) {
          same.push(usual);
          delta.push(changed);
        }
      }
      const replaced = before.filter((node) => !node.isConnected).length;
      const retainedFocus = document.activeElement === byId(other);
      hosts[0].fleet.containers[0].health = 'unknown';
      dispatch();
      if (dot(first) !== '#d0e2d9') throw new Error('Unknown health color incorrect');
      hosts[0].fleet.containers.shift();
      dispatch();
      if (byId(first) || dot(other) !== '#9df4bb') throw new Error('Removed workload retained');
      hosts[1].fleet.containers[0].health = 'unhealthy';
      dispatch();
      if (dot(other) !== '#ffb261') throw new Error('Health stale after membership change');
      const median = (v) => +v.sort((a, b) => a - b)[Math.floor(v.length / 2)].toFixed(2);
      return {
        method: 'Flat view, eden-state event through forced layout, 15 warm trials per case. Excludes paint.',
        workloadCount,
        unchangedMedianMs: median(same),
        healthChangeMedianMs: median(delta),
        originalWorkloadNodesReplaced: replaced,
        retainedFocus,
      };
    });
    assert.equal(timings.workloadCount, 2048);
    assert.equal(timings.originalWorkloadNodesReplaced, 0);
    assert.ok(timings.retainedFocus && indicators.hasFailureMessage);
    assert.equal(indicators.pickerSignal, 'signal stale');
    assert.equal(overlap.lastResponseNumber, 3);
    if (process.argv.includes('--check')) assert.ok(timings.healthChangeMedianMs < 16);
    assert.deepEqual(errors, []);
    console.log(
      JSON.stringify({ chromium: browser.version(), indicators, overlap, recovered, timings }, null, 2),
    );
  } finally {
    await browser.close();
  }
}
run().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
