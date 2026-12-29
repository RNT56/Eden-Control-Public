// End-to-end read-only checks against the existing private console.
// Supply an absolute local Playwright package directory as the sole argument.
const { execFileSync } = require('node:child_process');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const { chromium } = require(
  process.argv[2] ? path.resolve(process.argv[2]) : '../pilot/node_modules/playwright',
);
const root = path.join(__dirname, '..');
const out = path.join(root, '.local', 'environment-check');
const errors = [];
async function run() {
  process.umask(0o077);
  fs.mkdirSync(out, { mode: 0o700, recursive: true });
  const browser = await chromium.launch({
    headless: true,
    args: ['--enable-unsafe-swiftshader', '--use-angle=swiftshader'],
  });
  try {
    const page = await browser.newPage({ viewport: { width: 1320, height: 840 }, reducedMotion: 'reduce' });
    page.setDefaultTimeout(75000);
    page.on('pageerror', (err) => errors.push(err.message));
    await page.route('**/*', (route) => {
      const url = new URL(route.request().url());
      if (url.hostname !== '127.0.0.1') {
        errors.push('non-loopback request');
        return route.abort();
      }
      if (
        ['/api/threats', '/api/response', '/api/mitigation'].includes(url.pathname) &&
        route.request().method() !== 'GET'
      ) {
        errors.push('Unexpected monitoring action');
        return route.abort();
      }
      return route.continue();
    });
    const launch = execFileSync('python3', ['-m', 'console.server', '--link'], {
      cwd: root,
      encoding: 'utf8',
    }).trim();
    await page.goto(launch);
    const shot = async (label) => page.screenshot({ path: path.join(out, label + '.png') });
    const pick = (name) => page.locator('.station-label[data-node="' + name + '"]');
    const inspector = page.locator('#inspector');
    const home = async () => {
      await page.keyboard.press('Escape');
      await inspector.waitFor({ state: 'hidden' });
    };
    await page.waitForSelector('#world-loading', { state: 'hidden' });
    assert.equal(await page.locator('#world').isVisible(), true);
    assert.equal(await page.locator('.main-shell').isVisible(), false);
    assert.equal(await page.locator('.station-label').count(), 5);
    assert.equal(await page.locator('#world-tooltip').isVisible(), false);
    const config = await page.evaluate(() => window.edenApi.servers());
    const monitoring = await page.evaluate(() => window.edenApi.threats());
    if (monitoring.allowed && monitoring.hosts.coordinator?.state === 'off') {
      await page.locator('#scene-guard').click();
      await inspector.locator('[data-guard=enable]').waitFor();
      assert.match(await inspector.innerText(), /Eden-Threats\.command/);
      if (monitoring.hosts.coordinator.defense) {
        assert.equal(monitoring.hosts.coordinator.defense.state, 'idle');
        assert.match(await inspector.innerText(), /Eden-Defense\.command/);
        assert.equal(await inspector.locator('[data-guard=mitigate-check]').count(), 1);
        assert.equal(
          await inspector.locator('[data-guard=mitigate-apply],[data-guard=mitigate-arm]').count(),
          0,
        );
      }
      await page.mouse.move(50, 90);
      await shot('threats-off');
      await inspector.locator('[data-guard=test-critical]').click();
      await inspector.getByText('Simulated host warning. Monitoring is off.').waitFor();
      await inspector.locator('.guard-plans').getByText('Example response').waitFor();
      assert.equal(await inspector.locator('.guard-controls').count(), 0);
      assert.equal(await page.locator('#scene-guard').getAttribute('data-risk'), 'unknown');
      assert.equal(await page.locator('.station-label[data-preview]').count(), 1);
      assert.equal(await inspector.locator('.guard-primary').isDisabled(), true);
      await page.mouse.move(50, 90);
      await shot('test-lights');
      await inspector.locator('[data-close]').click();
      assert.equal(await page.locator('[data-preview]').count(), 0);
      const after = await page.evaluate(() => window.edenApi.threats(null, 'coordinator'));
      assert.equal(after.hosts.coordinator.state, 'off');
      assert.equal(after.hosts.coordinator.history, undefined);
    }
    assert.equal(config.vendor, null);
    if (config.enabled && !config.pairing) {
      await page.locator('#add-server').click();
      await page.locator('#server-setup [data-do=pair]').click();
      assert.match(await page.locator('#server-setup').innerText(), /Enrollment is off/);
      assert.equal(await page.locator('#server-setup textarea').count(), 0);
      await page.locator('#server-setup [data-do=close]').click();
      await page.locator('#server-setup').waitFor({ state: 'hidden' });
    }
    await shot('environment');
    await page.mouse.move(655, 336);
    await page.waitForSelector('#world-tooltip');
    assert.match(await page.locator('#world-tooltip').innerText(), /Eden Control/);
    await page.mouse.click(655, 336);
    await inspector.waitFor();
    assert.match(await inspector.innerText(), /Task admission/);
    await page.locator('[data-open="metrics"]').click();
    await page.waitForSelector('[data-resource="memory_bytes"]');
    await page.locator('[data-resource="memory_bytes"]').click();
    assert.equal(await page.locator('[data-resource="memory_bytes"]').getAttribute('aria-pressed'), 'true');
    await page.locator('.return-home').click();
    await page.waitForSelector('body:not(.tool-open) #world');
    await home();
    await page.locator('#connections').click();
    assert.equal(await inspector.locator('h2').innerText(), 'Connections');
    assert.match(await inspector.innerText(), /Shared networks/);
    await page.waitForFunction(
      () => !document.querySelector('#inspector').innerText.includes('Waiting for a network sample'),
    );
    await shot('connections');
    await inspector.locator('[data-focus="host:coordinator"]').first().click();
    assert.equal(await page.locator('#environment').getAttribute('data-focused'), 'host:coordinator');
    await home();
    await pick('host:coordinator').click();
    const counts = await page.evaluate(() => window.Eden.state.host.fleet?.containers?.length || 0);
    assert.equal(await page.locator('.fleet-list .part-row').count(), counts);
    if (counts > 1) {
      await page.locator('.fleet-list .part-row').nth(1).click();
      assert.match(await inspector.innerText(), /Restarts/);
      await shot('container');
    }
    await home();
    await page.evaluate(() => window.Eden.refresh({ quiet: true, background: true }));
    await pick('evidence').click();
    await page.waitForFunction(() => window.Eden.state.evidence !== undefined, null, { timeout: 10000 });
    await page.evaluate(() => window.Eden.refresh({ quiet: true, background: true }));
    // The full dashboard refresh below intentionally discards the inspector's lazy data.
    const evidenceAvailable = await page.evaluate(() => window.Eden.state.evidence.available !== false);
    if (process.env.EDEN_FIXTURE_EVIDENCE)
      assert.equal(evidenceAvailable, process.env.EDEN_FIXTURE_EVIDENCE === 'present');
    if (await page.evaluate(() => window.Eden.state.evidence.fresh))
      assert.match(await inspector.innerText(), /Verified/);
    await home();
    await page.locator('#scene-search').click();
    await page.waitForSelector('#command-dialog[open]');
    await page.keyboard.press('Escape');
    await page.locator('#command-dialog').waitFor({ state: 'hidden' });
    await page.evaluate(() => window.Eden.navigate('metrics'));
    const disk = page.locator('[data-resource=disk_available]');
    await disk.focus();
    await page.evaluate(() => window.Eden.refresh());
    await page.locator('.page-content[data-loaded=metrics]').waitFor();
    assert.ok(await disk.evaluate((el) => el === document.activeElement));
    await page.locator('.chart-readings summary').click();
    await page.locator('.chart-readings input').press('ArrowLeft');
    await page.locator('.chart-readings table tbody tr').first().waitFor({ timeout: 5000 });
    const slider = page.locator('.chart-readings input');
    const sample = await slider.getAttribute('aria-valuetext');
    await page.setViewportSize({ width: 320, height: 568 });
    await page.waitForFunction(() => document.querySelector('.resource-chart').viewBox.baseVal.width < 320);
    assert.equal(await slider.getAttribute('aria-valuetext'), sample);
    assert.ok(await slider.evaluate((el) => document.activeElement === el));
    await page.evaluate(() => window.Eden.refresh());
    assert.equal(await slider.getAttribute('aria-valuetext'), sample);
    await page.setViewportSize({ width: 1320, height: 840 });
    await page.evaluate(() => window.Eden.navigate('infrastructure'));
    await page.locator('.page-content[data-loaded=infrastructure]').waitFor();
    const links = page.locator('.tool-nav a');
    assert.equal(await links.count(), 6);
    for (const link of await links.all()) {
      await link.hover();
      const label = link.locator('span');
      await label.waitFor();
      assert.ok(await label.evaluate((el) => {
        const range = document.createRange();
        range.selectNodeContents(el);
        const box = el.getBoundingClientRect();
        return range.getClientRects().length === 1 && box.left >= 0 && box.right <= innerWidth &&
          box.top >= 0 && box.bottom <= innerHeight && el.scrollWidth <= el.clientWidth;
      }), 'Workspace label wrapped or clipped: ' + await label.textContent());
    }
    const gate = page.locator('.gate-disclosure').first();
    await gate.locator('summary').click();
    await page.evaluate(() => window.Eden.refresh());
    assert.ok(await gate.evaluate((el) => el.open));
    await page.locator('.return-home').click();
    for (const id of ['missions', 'projects', 'evidence', 'settings']) {
      await page.locator('#scene-' + id).click();
      await page.waitForSelector('body.tool-open .page-content');
      await page.waitForSelector('.page-content[data-loaded="' + id + '"]');
      if (id === 'evidence') {
        await page.locator(evidenceAvailable ? '.es-run-strip' : '.es-unavailable').waitFor();
        if (evidenceAvailable) {
          await page.setViewportSize({ width: 320, height: 568 });
          await page.locator('[data-es-tab=visual]').press('ArrowRight');
          assert.ok(await page.locator('[data-es-tab=assertions]').evaluate(el => el === document.activeElement));
          await page.keyboard.press('Home');
          assert.ok(await page.locator('[data-es-tab=visual]').evaluate(el => el === document.activeElement));
          for (const step of [1, 2, 3, 4, 0]) {
            await page.locator('[data-es-picker]').focus();
            await page.getByLabel('Recorded step', { exact: true }).selectOption(String(step));
            assert.ok(await page.locator('[data-es-picker]').evaluate(el => el === document.activeElement));
            if (step === 1) await page.locator('.es-diff-file').first().waitFor();
            if (step === 4) {
              await page.locator('#evidence-panel [data-es-events]').click();
              assert.ok(await page.locator('[data-es-tab=logs]').evaluate(el => el === document.activeElement));
              await page.locator('[data-es-log=events].is-active').waitFor();
              await page.keyboard.press('Home');
            }
            if (step === 2) await page.locator('.es-assertion-row').first().waitFor();
            if (step === 3) await page.locator('.es-negative').waitFor();
          }
          await page.locator('.es-summary summary').click();
          for (const tab of ['assertions', 'logs', 'diff', 'visual']) {
            await page.locator('[data-es-tab="' + tab + '"]').click();
            assert.ok(await page.locator('.main-shell').evaluate(el => el.scrollWidth <= el.clientWidth));
            assert.ok(await page.locator('.es-summary').evaluate(el => el.open));
          }
          await page.locator('.es-summary summary').click();
          await page.setViewportSize({ width: 1320, height: 840 });
        }
        const picker = page.locator('.es-trial-picker select');
        if ((await picker.locator('option').count()) > 1) {
          const trial = await picker.locator('option').last().getAttribute('value');
          await picker.selectOption(trial);
          await page.waitForFunction(value => document.querySelector('.es-download-index')?.href
            .includes('trial=' + value), trial);
          await page.locator('.es-summary summary').click();
          await page.locator('.es-download-index[href*="trial=' + trial + '"]').waitFor();
        }
      }
      assert.doesNotMatch(
        await page.locator('.page-content').innerText(),
        /could not be loaded|being connected to its local data/,
      );
      await page.locator('.return-home').click();
      await page.waitForSelector('body:not(.tool-open) #world');
    }
    const before = await page.locator('html').getAttribute('data-theme');
    await page.locator('#scene-theme').click();
    assert.notEqual(await page.locator('html').getAttribute('data-theme'), before);
    await page.setViewportSize({ width: 390, height: 844 });
    await page.waitForTimeout(1000);
    await shot('phone');
    await pick('eden').click();
    await inspector.waitFor();
    await shot('phone-focus');
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.deepEqual(errors, []);
    console.log(
      'Spatial checks passed with ' +
        counts +
        ' measured containers. No external browser requests or operator actions.',
    );
  } finally {
    await browser.close();
  }
}
run().catch((err) => {
  console.error(err.message.replace(/#token=[A-Za-z0-9_-]+/g, '[private]'));
  process.exitCode = 1;
});
