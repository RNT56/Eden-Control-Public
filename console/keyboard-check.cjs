// Flat-first, high-contrast and keyboard-only checks for the disposable loopback console.
const { execFileSync } = require('node:child_process');
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require(path.resolve(process.argv[2]));

async function baseline(page, target, dialog = false) {
  for (const [width, height] of [[390, 844], [900, 720]]) {
    await page.setViewportSize({ width, height });
    await target.scrollIntoViewIfNeeded();
    const box = await target.boundingBox();
    assert.ok(box && box.x >= -1 && box.x + box.width <= width + 1);
    assert.ok(box.height >= 32 && box.width >= 120);
    if (dialog) {
      assert.equal(Math.round(box.width), Math.min(560, width - 32));
      assert.ok(Math.abs(box.x + box.width / 2 - width / 2) < 1);
      assert.ok(box.y >= 23 && box.height <= height - 47);
    }
    assert.ok(await target.evaluate((el) => el.scrollWidth <= el.clientWidth + 1));
  }
}

async function check() {
  assert.equal(process.env.EDEN_SYNC_ENABLED, '0');
  assert.match(process.cwd(), /\/eden-ui-[^/]+$/);
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({
      forcedColors: 'active', reducedMotion: 'reduce', viewport: { width: 900, height: 720 },
    });
    const errors = [], fetched = [];
    page.setDefaultTimeout(15000);
    page.on('pageerror', (err) => errors.push(err.message));
    await page.addInitScript(() => localStorage.setItem('eden-view', 'flat'));
    await page.route('**/*', async (route) => {
      const url = new URL(route.request().url());
      if (url.hostname !== '127.0.0.1' || url.pathname === '/api/action') {
        errors.push('Unexpected request');
        return route.abort();
      }
      fetched.push(url.pathname);
      if (url.pathname === '/api/tool' && url.search === '?missions') {
        const response = await route.fetch();
        const data = await response.json();
        data.control.missions = [{
          id: 'layout', repository: 'example/sample', version: 4, objective: 'Review the release notes',
          stages: ['architect', 'implementer', 'reviewer', 'verifier'].map((role, index) => ({
            role, scope: 'Review release notes', status: index ? 'waiting' : 'in-progress',
          })),
        }];
        return route.fulfill({ response, json: data });
      }
      if (url.pathname !== '/api/state') return route.continue();
      const response = await route.fetch();
      const data = await response.json();
      const fleet = data.hosts[0]?.fleet;
      if (fleet?.rows?.length) {
        const original = fleet.rows[0];
        fleet.rows = Array.from({ length: 64 }, (_, i) =>
          original.map((v, j) => ['id', 'instance', 'label'].includes(data.columns[j]) ? 'fixture-' + i : v),
        );
      }
      return route.fulfill({ response, json: data });
    });
    const url = execFileSync('python3', ['-m', 'console.server', '--link'], { encoding: 'utf8' }).trim();
    await page.goto(url);
    const group = page.locator('#atlas [data-box]');
    await group.first().waitFor();
    const cold = await page.evaluate(() => {
      const entries = performance.getEntriesByType('resource').filter((entry) =>
        new URL(entry.name).pathname.startsWith('/static/'));
      return {
        flat_ready_ms: Math.round(performance.now()),
        static_transfer_bytes: entries.reduce((sum, entry) => sum + entry.transferSize, 0),
        static_body_bytes: entries.reduce((sum, entry) => sum + entry.encodedBodySize, 0),
      };
    });
    assert.ok(cold.static_body_bytes > 0 && cold.static_transfer_bytes > 0);
    console.log('EDEN_FLAT ' + JSON.stringify(cold));
    assert.deepEqual(fetched.filter(route => /\/(mission|replay|project-page|controls-page)\.js$/.test(route)), []);
    assert.equal(await group.count(), 64);
    assert.equal(await page.locator('#atlas [data-box][tabindex="0"]').count(), 1);
    await group.first().focus();
    for (const [key, index] of [['ArrowRight', 1], ['End', 63], ['ArrowRight', 0], ['Home', 0]]) {
      await page.keyboard.press(key);
      assert.ok(await group.nth(index).evaluate((el) => el === document.activeElement));
    }
    await page.keyboard.press('Enter');
    await page.locator('#inspector').waitFor();
    await page.keyboard.press('Escape');
    await page.waitForFunction(() => document.activeElement?.hasAttribute('data-box'));
    const hostPicker = page.locator('#host-picker');
    await hostPicker.press('Enter');
    await page.keyboard.press('End');
    assert.ok(await page.locator('#host-options button:visible').last().evaluate(el => el === document.activeElement));
    await page.keyboard.press('Escape');
    assert.ok(await hostPicker.evaluate(el => el === document.activeElement));
    await page.locator('#scene-settings').press('Enter');
    await page.locator('.page-content[data-loaded=settings]').waitFor();
    const pause = page.getByRole('button', { name: 'Pause selected scope' });
    await pause.waitFor();
    await baseline(page, pause);
    const rail = page.locator('.tool-nav a');
    await rail.last().press('ArrowDown');
    assert.ok(await rail.first().evaluate(el => el === document.activeElement));
    assert.equal(new URL(page.url()).hash, '#settings');
    const role = page.locator('.field select').last();
    const choices = page.locator('#choice-list');
    // macOS may skip buttons during Tab traversal. Use the actual browser order.
    await role.press('Tab');
    const nextField = await page.evaluateHandle(() => document.activeElement);
    assert.ok(await nextField.evaluate(el => el.matches('button, textarea') && el.closest('main')));
    await role.click();
    await choices.waitFor();
    assert.ok(await choices.evaluate(el => el.tabIndex === 0 && el === document.activeElement && !!el.closest('main')));
    assert.equal(await choices.locator('[aria-selected=true]').count(), 1);
    await page.keyboard.press('End');
    await page.keyboard.press('Escape');
    assert.equal(await role.inputValue(), '*');
    assert.ok(await role.evaluate(el => el === document.activeElement));
    await role.press('Space');
    await page.keyboard.press('v');
    await page.keyboard.press('Enter');
    assert.equal(await role.inputValue(), 'verifier');
    await role.click();
    await choices.getByRole('option').first().click();
    assert.equal(await role.inputValue(), '*');
    await role.press('Space');
    await page.keyboard.press('End');
    await page.keyboard.press('Tab');
    assert.equal(await choices.count(), 0);
    assert.equal(await role.inputValue(), '*');
    assert.ok(await nextField.evaluate(el => el === document.activeElement));
    await nextField.dispose();
    const searchBox = await page.locator('#command-trigger').boundingBox();
    await role.click();
    await choices.waitFor();
    await page.mouse.click(searchBox.x + searchBox.width / 2, searchBox.y + searchBox.height / 2);
    assert.equal(await choices.count(), 0);
    assert.equal(await page.locator('#command-dialog[open]').count(), 0);
    assert.ok(await role.evaluate(el => el === document.activeElement));
    await page.setViewportSize({ width: 320, height: 568 });
    await page.locator('.tool-select').click();
    await choices.waitFor();
    assert.equal(await choices.getByRole('option').count(), 6);
    assert.ok(await choices.evaluate(el => {
      const { left, right, top, bottom } = el.getBoundingClientRect();
      return left >= 0 && right <= innerWidth && top >= 0 && bottom <= innerHeight;
    }));
    await page.keyboard.press('Escape');
    await page.setViewportSize({ width: 900, height: 720 });
    await page.locator('.skip-link').press('Enter');
    assert.equal(new URL(page.url()).hash, '#settings');
    assert.ok(await page.locator('#page-view').evaluate(el => el === document.activeElement));
    await page.keyboard.press('Control+k');
    const search = page.locator('#command-search');
    assert.equal(await search.getAttribute('aria-expanded'), 'true');
    await search.fill('no matching tool');
    assert.equal(await search.getAttribute('aria-activedescendant'), null);
    await search.fill(' resources ');
    assert.equal(await search.getAttribute('aria-activedescendant'), 'cmd-metrics');
    await search.fill('');
    await search.press('ArrowUp');
    assert.equal(await search.getAttribute('aria-activedescendant'), 'cmd-theme');
    assert.ok(await search.evaluate(el => el === document.activeElement));
    await search.press('Escape');
    await page.locator('#command-dialog').waitFor({ state: 'hidden' });
    await page.waitForFunction(() => document.querySelector('#command-search').getAttribute('aria-expanded') === 'false');
    await page.locator('.return-home').press('Enter');
    await page.locator('body:not(.tool-open) #scene-missions').waitFor();
    assert.ok(await page.locator('#scene-settings').evaluate(el => el === document.activeElement));
    await page.locator('#scene-missions').press('Enter');
    await page.locator('.page-content[data-loaded=missions]').waitFor();
    const opener = page.getByRole('button', { name: '+ New mission', exact: true });
    await opener.press('Enter');
    const dialog = page.getByRole('dialog', { name: 'New mission' });
    await dialog.waitFor();
    await baseline(page, dialog, true);
    assert.ok(await dialog.getAttribute('aria-describedby'));
    // Simulate the visual viewport resize and pan produced by a phone keyboard.
    // The full-size layout viewport remains unchanged.
    await page.setViewportSize({ width: 390, height: 844 });
    await dialog.locator('textarea').focus();
    const geometry = await dialog.evaluate(async el => {
      const viewport = window.visualViewport;
      const frame = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      try {
        Object.defineProperties(viewport, {
          height: { value: 390, configurable: true },
          offsetTop: { value: 76, configurable: true },
        });
        viewport.dispatchEvent(new Event('resize'));
        await frame();
        const field = el.querySelector('textarea').getBoundingClientRect();
        const body = el.querySelector('.mc-dialog-body').getBoundingClientRect();
        const footer = el.querySelector('.mc-dialog-footer').getBoundingClientRect();
        return [el.getBoundingClientRect().top, field.top - body.top, body.bottom - field.bottom, footer.bottom];
      } finally {
        delete viewport.height;
        delete viewport.offsetTop;
        viewport.dispatchEvent(new Event('resize'));
        await frame();
      }
    });
    assert.ok(geometry[0] >= 76 && geometry[1] >= -1 && geometry[2] >= -1 && geometry[3] <= 466,
      'Keyboard obscured the objective or its actions ' + JSON.stringify(geometry));
    assert.equal(await page.locator('html[data-keyboard]').count(), 0);
    await page.keyboard.press('Control+k');
    assert.equal(await page.locator('dialog[open]').count(), 1);
    assert.ok(await dialog.isVisible());
    await page.keyboard.press('Escape');
    await dialog.waitFor({ state: 'detached' });
    assert.ok(await opener.evaluate((el) => el === document.activeElement));
    const roles = page.locator('.mc-role-tab');
    assert.equal(await roles.count(), 4);
    const implementer = await roles.nth(1).elementHandle();
    await roles.nth(1).press('Enter');
    assert.ok(await roles.nth(1).evaluate((el) => el === document.activeElement));
    assert.ok(await implementer.evaluate((el) => el.isConnected && el.getAttribute('aria-pressed') === 'true'));
    assert.equal(await page.locator('.mc-current-stage').getAttribute('aria-label'), 'Implementer');
    await implementer.dispose();
    await roles.first().press('Enter');
    assert.equal(await page.locator('.mc-current-stage').getAttribute('aria-label'), 'Architect');
    // Move on immediately after close, before the queued close event is delivered.
    assert.ok(await opener.evaluate(async (button) => {
      button.focus();
      button.click();
      const modal = document.querySelector('.mc-dialog[open]');
      const closed = new Promise(resolve => modal.addEventListener('close', resolve, { once: true }));
      modal.close();
      const role = document.querySelector('.mc-role-tab.active');
      role.focus();
      await closed;
      return document.activeElement === role;
    }), 'Closing a mission dialog stole focus from the next action');
    const result = page.getByRole('dialog', { name: 'Record local stage result' });
    await page.getByRole('button', { name: 'Record stage result' }).press('Enter');
    await result.waitFor();
    const outcome = result.locator('select');
    await outcome.click();
    await result.locator('#choice-list').waitFor();
    await page.keyboard.press('Escape');
    assert.ok(await result.isVisible());
    assert.ok(await outcome.evaluate(el => el === document.activeElement));
    for (const [width, height] of [[320, 568], [390, 720], [844, 390], [1360, 870]]) {
      await page.setViewportSize({ width, height });
      const fits = await result.evaluate((el) => {
        const body = el.querySelector('.mc-dialog-body');
        const footer = el.querySelector('.mc-dialog-footer');
        const rect = footer.getBoundingClientRect();
        body.scrollTop = body.scrollHeight;
        return el.scrollWidth <= el.clientWidth && body.scrollWidth <= body.clientWidth &&
          body.clientHeight > 60 && rect.bottom <= innerHeight && rect.top >= 0 &&
          Math.abs(footer.getBoundingClientRect().top - rect.top) < 1;
      });
      assert.ok(fits, 'Stage form and fixed actions must fit at ' + width + '×' + height);
    }
    await page.keyboard.press('Escape');
    await result.waitFor({ state: 'detached' });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.getByLabel('Switch workspace').selectOption('settings');
    await page.locator('.page-content[data-loaded=settings]').waitFor();
    await page.setViewportSize({ width: 1360, height: 870 });
    await page.locator('.tool-nav a[href="#missions"]').click();
    await page.locator('.page-content[data-loaded=missions]').waitFor();
    // Navigate away from an unfinished read and verify cancellation before the next page renders.
    await page.evaluate(() => {
      const original = window.fetch;
      window.fetch = (input, options) => {
        if (input !== '/api/tool?settings') return original(input, options);
        window.fetch = original;
        window.pendingTool = true;
        return new Promise((resolve, reject) => {
          options.signal.addEventListener('abort', () => {
            window.cancelledTool = true;
            reject(options.signal.reason);
          }, { once: true });
        });
      };
      location.hash = 'settings';
    });
    await page.waitForFunction(() => window.pendingTool);
    await page.evaluate(() => { location.hash = 'missions'; });
    await page.waitForFunction(() => window.cancelledTool);
    await page.locator('.page-content[data-loaded=missions]').waitFor();
    assert.deepEqual(fetched.filter((route) => /\/(world|three\.module)\.js$/.test(route)), []);
    let offline = true;
    await page.route('**/api/state?*', (route) => offline
      ? route.fulfill({ status: 503, json: { error: 'Temporary read failure' } })
      : route.fallback());
    await page.reload();
    await page.locator('.connection-state').waitFor();
    offline = false;
    await page.getByRole('button', { name: 'Retry connection' }).click();
    await page.locator('.page-content[data-loaded=missions]').waitFor();
    await page.route('**/api/session', (route) =>
      route.fulfill({ status: 401, json: { error: 'Session unavailable' } }));
    await page.reload();
    await page.locator('.connection-state').waitFor();
    assert.equal(await page.locator('#page-view [role=alert]').count(), 1);
    assert.equal(await page.locator('.connection-state button').count(), 0);
    await page.keyboard.press('Meta+k');
    assert.equal(await page.locator('dialog[open]').count(), 0);
    assert.deepEqual(errors, []);
    console.log('Flat-first asset loading, forced colors, keyboard focus and 64-workload navigation passed.');
  } finally {
    await browser.close();
  }
}
check().catch((err) => {
  console.error(err.message.replace(/#token=[A-Za-z0-9_-]+/g, '[private]'));
  process.exitCode = 1;
});
