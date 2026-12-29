// Integration checks for the private spatial/vector console.
// Execute against the running console:
//   node console/view-check.cjs /absolute/path/to/playwright
// State fixtures intercept authenticated responses only; no DB/profile writes.
const { execFileSync } = require('node:child_process');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(
  process.argv[2] ? path.resolve(process.argv[2]) : '../pilot/node_modules/playwright',
);

const root = path.join(__dirname, '..');
const out = path.join(root, '.local', 'view-check');
const errors = [];
const cases = [];
const clone = (value) => JSON.parse(JSON.stringify(value));

function launchLink() {
  const link = execFileSync('python3', ['-m', 'console.server', '--link'], {
    cwd: root,
    encoding: 'utf8',
    timeout: 15000,
  }).trim();
  const url = new URL(link);
  assert.equal(url.hostname, '127.0.0.1', 'Console launch must remain on loopback');
  return link;
}

async function ready(page) {
  await page.waitForFunction(() => window.Eden?.state && window.edenApi?.ready);
  await page.locator('#mode-flat').waitFor({ state: 'visible' });
  await page.waitForFunction(() => {
    const env = document.querySelector('#environment');
    return ['flat', '3d'].includes(env?.dataset.view) && env.dataset.transition === 'idle';
  });
}

async function view(page, mode) {
  const button = page.locator('#mode-' + mode);
  await button.click();
  await page.waitForFunction((wanted) => {
    const env = document.querySelector('#environment');
    return env.dataset.view === wanted && env.dataset.transition === 'idle';
  }, mode);
  assert.equal(await button.getAttribute('aria-pressed'), 'true', mode + ' mode must be selected');
  assert.equal(
    await page.locator('#mode-' + (mode === 'flat' ? '3d' : 'flat')).getAttribute('aria-pressed'),
    'false',
    'Only one view mode may be selected',
  );
}

async function reset(page) {
  await page.keyboard.press('Escape');
  await page.locator('#inspector').waitFor({ state: 'hidden' });
  await page.waitForFunction(
    () =>
      !document.querySelector('#environment').dataset.focused &&
      document.querySelector('#atlas').dataset.flying !== 'true',
  );
}

async function focused(page, id, heading) {
  await page.locator('#inspector').waitFor({ state: 'visible' });
  await page.waitForFunction((value) => document.querySelector('#environment').dataset.focused === value, id);
  if (heading) assert.equal((await page.locator('#inspector h2').innerText()).trim(), heading);
}

async function checkSvg(page) {
  assert.equal(
    await page.locator('#atlas').evaluate((node) => {
      const svg = node instanceof SVGElement ? node : node.querySelector('svg');
      return Boolean(svg && svg.querySelector('path,rect,polygon,circle,ellipse,line'));
    }),
    true,
    'Flat atlas must contain real SVG geometry',
  );
  assert.ok(
    await page.locator('#atlas [data-station^="host:"],#atlas [data-station="fleet"]').count(),
    'Fleet must be interactive',
  );
}

async function inspectRenderedServices(page) {
  const rows = await page.evaluate(() => window.Eden.state.host?.fleet?.containers || []);
  const host = await page.evaluate(() => window.Eden.state.host?.id);
  const ids = await page
    .locator('#atlas [data-box]')
    .evaluateAll((nodes) => [...new Set(nodes.map((node) => node.dataset.box))]);
  const normalize = (id) => id.slice(('box:' + host + ':').length);
  assert.ok(
    ids.every((id) => rows.some((row) => row.id === normalize(id))),
    'Every rendered individual box must refer to an observed container',
  );
  if (!rows.length) {
    assert.equal(ids.length, 0, 'An empty fleet must not invent individual service boxes');
    return 0;
  }
  assert.ok(ids.length, 'An observed fleet should render individual boxes');
  assert.equal(ids.length, rows.length, 'Each observed container needs a vector box');
  // Inspect the first individual box per rendered project/service. Never assume
  // a fixed live host inventory or treat a placeholder rack as an observation.
  const seen = new Set();
  for (const id of ids) {
    const row = rows.find((item) => item.id === normalize(id));
    const service = row.project + '/' + (row.service || row.id);
    if (seen.has(service)) continue;
    seen.add(service);
    const box = page.locator('#atlas [data-box]');
    // Attribute values are observations, so pass them as data instead of CSS.
    const index = await box.evaluateAll(
      (nodes, selected) => nodes.findIndex((node) => node.dataset.box === selected),
      id,
    );
    assert.ok(index >= 0, 'Observed SVG service box must remain visible');
    await box.nth(index).click();
    await focused(page, id, row.label);
    assert.match(await page.locator('#inspector').innerText(), /Restarts/);
    await reset(page);
  }
  return seen.size;
}

async function openPage(browser, label, options = {}) {
  const context = await browser.newContext({
    viewport: { width: 1320, height: 840 },
    reducedMotion: options.reducedMotion || 'reduce',
  });
  const page = await context.newPage();
  page.setDefaultTimeout(75000);
  page.on('pageerror', (error) => errors.push(label + ': ' + error.message));
  if (options.noWebGL) {
    await page.addInitScript(() => {
      const getContext = HTMLCanvasElement.prototype.getContext;
      HTMLCanvasElement.prototype.getContext = function (kind, ...args) {
        if (/^(webgl2?|experimental-webgl)$/i.test(String(kind))) return null;
        return getContext.call(this, kind, ...args);
      };
    });
  }
  await page.route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.hostname !== '127.0.0.1') {
      errors.push(label + ': non-loopback request blocked');
      return route.abort();
    }
    if (url.pathname === '/api/connections' && options.transform) {
      const cross = options.transform === multipleHosts;
      return route.fulfill({
        json: {
          schema: 'eden.connections/v1',
          state: 'sampled',
          at: Math.floor(Date.now() / 1000),
          ttl: 45,
          coverage: cross
            ? [
                { host: 'coordinator', state: 'observed' },
                { host: 'fictional-edge', state: 'partial' },
              ]
            : [],
          links: cross
            ? [
                {
                  a: { host: 'coordinator', instance: 'fictional-fictional-alpha' },
                  b: { host: 'fictional-edge', instance: 'fictional-fictional-alpha' },
                  count: 3,
                },
              ]
            : [],
          networks: cross
            ? [{ host: 'coordinator', instances: ['fictional-fictional-alpha', 'fictional-fictional-beta'] }]
            : [],
        },
      });
    }
    if (
      (url.pathname === '/api/servers' &&
        request.method() === 'POST' &&
        request.postDataJSON().action !== 'status') ||
      url.pathname === '/api/action' ||
      url.pathname === '/api/logout'
    ) {
      errors.push(label + ': operator mutation attempted');
      return route.abort();
    }
    if (url.pathname === '/api/state' && options.transform) {
      // route.fetch retains the real authenticated cookie/session. Refuse an
      // unauthenticated response rather than replacing it with a fake success.
      const response = await route.fetch();
      assert.equal(response.status(), 200, label + ': state request must be authenticated');
      const original = await response.json();
      const transformed = options.transform(clone(original));
      return route.fulfill({ response, json: transformed });
    }
    return route.continue();
  });
  await page.goto(launchLink());
  await ready(page);
  return { context, page };
}

function syntheticFleet(state) {
  const at = Math.floor(Date.now() / 1000);
  const row = (id, project, service, label) => ({
    id,
    project,
    service,
    label,
    instance: 'fictional-' + id,
    health: 'healthy',
    age_seconds: 900,
    restarts: 0,
    limits: { memory_bytes: 256 * 1024 ** 2 },
    usage: { memory_bytes: 32 * 1024 ** 2, cpu_pct: 0.1 },
  });
  state.host = {
    ...(state.host || {}),
    id: 'coordinator',
    hostname: 'Coordinator',
    system_name: 'Fictional Coordinator',
    at,
    health: 'healthy',
    incidents: [],
    fleet: {
      at,
      containers: [
        row('fictional-eden', 'eden', 'coordinator', 'Fictional Eden'),
        row('fictional-alpha', 'fixture-alpha', 'web', 'Fictional alpha'),
        row('fictional-beta', 'fixture-beta', 'database', 'Fictional beta'),
      ],
    },
  };
  state.hosts = [clone(state.host)];
  return state;
}

function multipleHosts(state) {
  syntheticFleet(state);
  const secondary = clone(state.host);
  secondary.id = 'fictional-edge';
  secondary.coordinator = false;
  secondary.hostname = 'Fictional Edge';
  secondary.system_name = 'Fictional Edge';
  secondary.fleet.containers = secondary.fleet.containers
    .filter((row) => row.project !== 'eden')
    .slice(0, 1)
    .map((row) => ({ ...row, id: 'fictional-alpha', label: 'Fictional edge web' }));
  state.hosts.push(secondary);
  return state;
}

function denseFleet(state) {
  const fixture = multipleHosts(state),
    host = fixture.hosts[1];
  const row = host.fleet.containers[0];
  host.fleet.containers = Array.from({ length: 128 }, (_, index) => ({
    ...row,
    id: 'workload-' + index,
    label: 'Unit ' + index,
    kind: index % 2 ? 'container' : 'service',
    engine: index % 2 ? 'docker' : 'system',
  }));
  fixture.host = host;
  fixture.hosts = [host];
  return fixture;
}

async function run() {
  process.umask(0o077);
  fs.mkdirSync(out, { recursive: true, mode: 0o700 });
  const browser = await chromium.launch({
    headless: true,
    args: ['--enable-unsafe-swiftshader', '--use-angle=swiftshader'],
  });
  try {
    const { context, page } = await openPage(browser, 'live', { reducedMotion: 'no-preference' });
    try {
      await view(page, '3d');
      const canvas = page.locator('#world');
      await canvas.waitFor({ state: 'visible' });
      await page.waitForFunction(() => {
        const canvas = document.querySelector('#world');
        return ['yaw', 'pitch', 'zoom'].every(
          (key) => canvas.dataset[key] !== undefined && Number.isFinite(Number(canvas.dataset[key])),
        );
      });
      const before = await canvas.evaluate((node) => ({ ...node.dataset }));
      const bounds = await canvas.boundingBox();
      assert.ok(bounds && bounds.width > 0 && bounds.height > 0);
      const x = bounds.x + bounds.width * 0.58;
      const y = bounds.y + bounds.height * 0.52;
      await page.mouse.move(x, y);
      await page.mouse.down();
      await page.mouse.move(x + 115, y + 75, { steps: 15 });
      await page.mouse.up();
      await page.waitForFunction((initial) => {
        const data = document.querySelector('#world').dataset;
        return (
          Math.abs(Number(data.yaw) - Number(initial.yaw)) > 0.01 &&
          Math.abs(Number(data.pitch) - Number(initial.pitch)) > 0.01
        );
      }, before);
      // Move through a vertical pole. A constrained orbit would stop at 90 degrees.
      await page.evaluate(() => {
        for (let i = 0; i < 6; i++)
          document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
      });
      await page.waitForFunction(() => Number(document.querySelector('#world').dataset.pitch) > 90);
      await page.screenshot({ path: path.join(out, 'orbit.png') });
      const zoomBefore = await canvas.getAttribute('data-zoom');
      await page.mouse.wheel(0, -180);
      await page.waitForFunction(
        (initial) => Math.abs(Number(document.querySelector('#world').dataset.zoom) - Number(initial)) > 0.01,
        zoomBefore,
      );
      await reset(page);
      const eden = page.locator('.station-label[data-node="eden"]');
      await eden.hover();
      await page.locator('#world-tooltip').waitFor({ state: 'visible' });
      assert.match(await page.locator('#world-tooltip').innerText(), /Eden Control/);
      await eden.click();
      await focused(page, 'eden', 'Eden Control');
      assert.match(await page.locator('#inspector').innerText(), /Task admission/);
      // Observe the actual transition contract without a timing-sensitive sleep.
      await page.evaluate(() => {
        window.__viewTransitions = [];
        new MutationObserver(() => {
          window.__viewTransitions.push(document.querySelector('#environment').dataset.transition);
        }).observe(document.querySelector('#environment'), {
          attributes: true,
          attributeFilter: ['data-transition'],
        });
      });
      await view(page, 'flat');
      await focused(page, 'eden', 'Eden Control');
      await checkSvg(page);
      assert.ok(
        await page.evaluate(() => window.__viewTransitions.includes('active')),
        'A motion-enabled mode change must expose an active transition',
      );
      await page.evaluate(() => {
        const click = (key) => document.querySelector('#mode-' + key).click();
        click('3d');
        click('flat');
        click('3d');
        click('flat');
      });
      await ready(page);
      assert.equal(await page.locator('#environment').getAttribute('data-view'), 'flat');
      await focused(page, 'eden', 'Eden Control');
      await view(page, '3d');
      await focused(page, 'eden', 'Eden Control');
      await reset(page);
      await view(page, 'flat');
      await page.locator('#atlas [data-station^="host:"],#atlas [data-station="fleet"]').first().click();
      await focused(page, 'host:coordinator');
      await reset(page);
      const services = await inspectRenderedServices(page);
      await page.mouse.move(15, 100);
      await page.waitForTimeout(210);
      await page.screenshot({ path: path.join(out, 'flat-live.png') });
      await page.locator('#scene-motion').click();
      await page.keyboard.press('f');
      await ready(page);
      assert.equal(await page.locator('#environment').getAttribute('data-view'), '3d');
      await page.keyboard.press('f');
      await ready(page);
      await page.locator('#scene-motion').click();
      await page.reload();
      await ready(page);
      assert.equal(
        await page.locator('#environment').getAttribute('data-view'),
        'flat',
        'Flat preference must survive a same-session reload',
      );
      await page.setViewportSize({ width: 390, height: 844 });
      await checkSvg(page);
      await page.screenshot({ path: path.join(out, 'flat-phone-fit.png') });
      await page.locator('#atlas [data-station^="host:"],#atlas [data-station="fleet"]').first().click();
      await focused(page, 'host:coordinator');
      assert.ok(
        await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
        'Small viewport must not overflow horizontally',
      );
      await page.waitForFunction(() => document.querySelector('#atlas').dataset.flying !== 'true');
      await page.screenshot({ path: path.join(out, 'flat-phone.png') });
      assert.ok(
        await page.locator('#atlas [data-box]').evaluateAll((items) =>
          items.every((item) => {
            const r = item.getBoundingClientRect();
            return r.left >= 0 && r.right <= innerWidth && r.top > 90 && r.bottom < innerHeight * 0.56;
          }),
        ),
        'Selected server and workload tray fit the phone',
      );
      await reset(page);
      await view(page, '3d');
      await page.locator('.station-label[data-node="eden"]').click();
      await focused(page, 'eden', 'Eden Control');
      await reset(page);
      cases.push('live 3D orbit/zoom, pinned switching, SVG services (' + services + '), persistence, phone');
    } finally {
      await context.close();
    }

    const observations = [
      [
        'no-host',
        (state) => {
          state.host = {};
          state.hosts = [];
          return state;
        },
      ],
      [
        'empty-fleet',
        (state) => {
          state.host = {
            ...(state.host || {}),
            id: 'coordinator',
            hostname: 'Coordinator',
            fleet: { at: Math.floor(Date.now() / 1000), containers: [] },
          };
          state.hosts = [clone(state.host)];
          return state;
        },
      ],
      ['fictional-fleet', syntheticFleet],
    ];
    // Exercise fleet replacement in the same live scene, including teardown of prior workloads.
    let project = observations[0][1];
    const session = await openPage(browser, 'changing-fleet', { transform: (state) => project(state) });
    try {
      const { page } = session;
      for (const [label, transform] of observations) {
        if (project !== transform) {
          project = transform;
          await page.evaluate(() => window.Eden.refresh());
          await ready(page);
        }
        await view(page, 'flat');
        await checkSvg(page);
        await page.locator('#atlas [data-station^="host:"],#atlas [data-station="fleet"]').first().click();
        if (label === 'no-host') {
          await page.locator('#server-setup .setup-choice').first().waitFor();
          await page.keyboard.press('Escape');
        } else {
          await focused(page, 'host:coordinator');
          await reset(page);
        }
        const services = await inspectRenderedServices(page);
        assert.equal(services, label === 'fictional-fleet' ? 3 : 0);
        await view(page, '3d');
        await page.locator('.station-label[data-node="eden"]').click();
        await focused(page, 'eden', 'Eden Control');
        await reset(page);
        cases.push(label + ' authenticated response fixture');
      }

      if (process.env.EDEN_SYNC_ENABLED === '0' && /\/eden-ui-[^/]+$/.test(root)) {
        const corpus = JSON.parse(fs.readFileSync(path.join(root, '.local/observation-views.json')));
        assert.deepEqual(corpus.map((row) => row.expected).sort(), ['healthy', 'partial', 'stale']);
        project = (state) => {
          state.hosts = corpus.map((row) => clone(row.host));
          state.host = state.hosts[0];
          return state;
        };
        await page.evaluate(() => window.Eden.refresh());
        await page.waitForSelector('#world[data-islands="3"][data-racks="0"]');
        for (const mode of ['flat', '3d']) {
          await view(page, mode);
          for (const { host, expected } of corpus) {
            await page.locator('#host-picker').click();
            await page.locator('#host-list [data-host-id="' + host.id + '"]').click();
            await focused(page, 'host:' + host.id);
            const status = await page.locator('#inspector .world-badge').first().textContent();
            assert.equal(status.toLowerCase(), expected, mode + ' must preserve observation health');
            await reset(page);
          }
        }
        cases.push('receiver corpus in Flat and 3D');
      }
    } finally {
      await session.context.close();
    }

    const profiles = await openPage(browser, 'multiple-hosts', { transform: multipleHosts });
    try {
      const { page } = profiles;
      const capture = async (name) => page.screenshot({ path: path.join(out, 'sample-' + name + '.png') });
      const pick = async (host) => {
        await page.locator('#host-picker').click();
        await page.locator('#host-list [data-host-id="' + host + '"]').click();
        await focused(page, 'host:' + host);
        assert.equal(await page.evaluate(() => window.Eden.state.host.id), host);
      };
      await page.waitForSelector('#world[data-islands="2"][data-racks="4"][data-routes="1"]');
      await page.waitForSelector('#world[data-geometries][data-textures]');
      const memory = () => page.locator('#world').evaluate((canvas) => ({
        geometries: Number(canvas.dataset.geometries), textures: Number(canvas.dataset.textures),
      }));
      const initial = await memory();
      assert.ok(initial.geometries > 0);
      await capture('shared');
      await pick('fictional-edge');
      assert.match(await page.locator('#inspector').innerText(), /Fictional edge web/);
      await page.locator('.fleet-list .part-row').click();
      await focused(page, 'box:fictional-edge:fictional-alpha', 'Fictional edge web');
      await view(page, 'flat');
      await focused(page, 'box:fictional-edge:fictional-alpha', 'Fictional edge web');
      await page.locator('.link-details [data-focus="box:coordinator:fictional-alpha"]').click();
      await focused(page, 'box:coordinator:fictional-alpha', 'Fictional alpha');
      assert.equal(await page.locator('#atlas [data-link="tcp"]').count(), 1);
      assert.equal(await page.locator('#atlas [data-link="network"]').count(), 1);
      await reset(page);
      assert.equal(await page.locator('#atlas [data-box]').count(), 4);
      await capture('flat');
      await pick('coordinator');
      await pick('fictional-edge');
      await view(page, '3d');
      await focused(page, 'host:fictional-edge');
      await reset(page);
      const final = await memory();
      console.log('EDEN_RENDER ' + JSON.stringify({ initial, final }));
      await page.setViewportSize({ width: 390, height: 844 });
      await view(page, 'flat');
      await capture('phone');
      await page.locator('#atlas [data-box="box:fictional-edge:fictional-alpha"]').click();
      await focused(page, 'box:fictional-edge:fictional-alpha', 'Fictional edge web');
      await page.reload();
      await ready(page);
      assert.equal(await page.evaluate(() => window.Eden.state.host?.id), 'fictional-edge');
      cases.push(
        'simultaneous islands, duplicate container IDs, reciprocal links, network membership, phone and both cameras',
      );
    } finally {
      await profiles.context.close();
    }

    const fallback = await openPage(browser, 'no-webgl', { noWebGL: true });
    try {
      const { page } = fallback;
      await page.locator('#atlas [data-station="projects"]').focus();
      await page.keyboard.press('Enter');
      await focused(page, 'projects', 'Repositories');
      await reset(page);
      assert.equal(await page.locator('#environment').getAttribute('data-view'), 'flat');
      await checkSvg(page);
      await page.locator('#atlas [data-station="eden"]').first().click();
      await focused(page, 'eden', 'Eden Control');
      await reset(page);
      const threeD = page.locator('#mode-3d');
      if (!(await threeD.isDisabled())) await threeD.click();
      await page.waitForFunction(() => document.querySelector('#environment').dataset.transition === 'idle');
      assert.equal(
        await page.locator('#environment').getAttribute('data-view'),
        'flat',
        'Unavailable WebGL must preserve the usable vector fallback',
      );
      await page.screenshot({ path: path.join(out, 'webgl-fallback.png') });
      cases.push('WebGL-disabled interactive fallback');
    } finally {
      await fallback.context.close();
    }
    const dense = await openPage(browser, 'dense', {
      transform: denseFleet,
    });
    try {
      const { page } = dense;
      assert.equal(await page.locator('#world').getAttribute('data-racks'), '128');
      await view(page, 'flat');
      assert.equal(await page.locator('#atlas [data-box]').count(), 128);
      await page.locator('#atlas [data-station^="host:"],#atlas [data-station="fleet"]').click();
      await page.locator('.fleet-filter').fill('Unit 126');
      assert.equal(await page.locator('.fleet-list .part-row:visible').count(), 1);
      await page.locator('.fleet-list .part-row:visible').click();
      await focused(page, 'box:fictional-edge:workload-126', 'Unit 126');
      await page.locator('.back-server').click();
      assert.equal(await page.locator('.fleet-filter').inputValue(), 'Unit 126');
      assert.equal(await page.locator('.workload-count').textContent(), '1 of 128');
      await page.locator('.fleet-list [aria-current=true]').click();
      await view(page, '3d');
      await focused(page, 'box:fictional-edge:workload-126', 'Unit 126');
      await page.screenshot({ path: path.join(out, 'dense-inspection.png') });
      cases.push('128 mixed workloads, filter and pinned service');
    } finally {
      await dense.context.close();
    }
    assert.deepEqual(errors, [], 'No page errors, remote requests or operator mutations');
    console.log('View checks passed: ' + cases.join('; ') + '.');
  } finally {
    await browser.close();
  }
}

module.exports = { openPage, view, denseFleet, errors };

if (require.main === module) run().catch((error) => {
  console.error(error.message.replace(/#token=[A-Za-z0-9_-]+/g, '[private]'));
  process.exitCode = 1;
});
