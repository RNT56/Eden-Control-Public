// Only the disposable project created by benchmarks/ui_checks.py may run these actions.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const { chromium } = require(path.resolve(process.argv[2]));
const root = path.join(__dirname, '..');
async function run() {
  assert.equal(process.env.EDEN_SYNC_ENABLED, '0');
  assert.equal(process.cwd(), root);
  assert.match(root, /\/eden-ui-[^/]+$/);
  assert.ok(fs.existsSync(path.join(root, '.local/orchestration.sqlite3')));
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1340, height: 840 }, reducedMotion: 'reduce' });
    page.setDefaultTimeout(10000);
    const errors = [];
    let reads = 0;
    let batches = 0;
    const actions = [];
    page.on('pageerror', (err) => {
      errors.push(err.message);
      console.error(err.message);
    });
    await page.route('**/*', (route) => {
      const url = new URL(route.request().url());
      if (url.hostname !== '127.0.0.1') {
        errors.push('external request');
        return route.abort();
      }
      if (url.pathname === '/api/state') reads++;
      if (url.pathname === '/api/projects/sites') batches++;
      if (url.pathname === '/api/projects/availability') actions.push(route.request().postDataJSON().action);
      return route.continue();
    });
    const link = () =>
      execFileSync('python3', ['-m', 'console.server', '--link'], { cwd: root, encoding: 'utf8' }).trim();
    await page.goto(link());
    await page.waitForFunction(() => window.Eden?.state);
    await page.evaluate(() => window.Eden.navigate('projects'));
    const button = (name) => page.getByRole('button', { name, exact: true });
    const project = (name) => page.locator('.mc-project-choice').filter({ hasText: name });
    const tab = (name) => page.locator('.pm-tab').filter({ hasText: name });
    const ready = () => page.locator('.page-content[data-loaded=projects]').waitFor();
    await ready();
    assert.equal(await page.locator('.mc-project-choice').count(), 4);
    await project('demo-store').getByText('Offline').waitFor();
    assert.equal(batches, 1);
    const menu = button('Project filters and sync');
    const options = page.locator('#project-options');
    assert.equal(await options.isVisible(), false);
    const count = (name) => page.locator('.pm-count').filter({ hasText: name });
    for (const [label, name] of [
      ['Online', 'sample-web'],
      ['Unknown', 'portal'],
      ['GitHub only', 'sample-lib'],
      ['Offline', 'demo-store'],
    ]) {
      await menu.click();
      assert.equal(await count(label).locator('strong').innerText(), '1');
      await count(label).click();
      assert.equal(await page.locator('.mc-project-choice:visible').count(), 1);
      await project(name).waitFor();
      await page.locator('.pm-hosting').getByText(label, { exact: true }).waitFor();
      assert.equal(await page.locator('.pm-switch').count(), ['Online', 'Offline'].includes(label) ? 1 : 0);
    }
    await menu.click();
    await count('Offline').click();
    assert.equal(await page.locator('.pm-domain').getAttribute('href'), 'https://demo-store.invalid/');
    await page.locator('.site-reading summary').click();
    await page
      .locator('.pm-hosting')
      .getByText(/HTTP 404/)
      .waitFor();
    await page.getByLabel('Find a project').fill('portal');
    assert.equal(await page.locator('.pm-switch').count(), 0);
    await page.getByLabel('Find a project').fill('missing-project');
    assert.equal(await page.locator('.pm-hosting').count(), 0);
    await page.getByLabel('Find a project').fill('');
    await button('Bring online… demo-store.invalid').click();
    await page.getByRole('dialog', { name: 'Bring online · demo-store' }).waitFor();
    await page.getByLabel('Type ONLINE shop to confirm').waitFor();
    await button('Cancel').click();
    await page.waitForTimeout(100);
    assert.deepEqual(actions, ['review', 'cancel']);
    for (const [direction, title, expected] of [
      ['ONLINE', 'Bring online', 'Online'],
      ['OFFLINE', 'Take offline', 'Offline'],
    ]) {
      await page.setViewportSize(
        direction === 'ONLINE' ? { width: 390, height: 844 } : { width: 1340, height: 840 },
      );
      await button(title + '… demo-store.invalid').click();
      const confirmation = page.getByLabel('Type ' + direction + ' shop to confirm');
      await confirmation.fill(direction + ' wrong');
      assert.ok(await button(title).isDisabled());
      assert.ok(await page.locator('dialog[open]').evaluate((el) => el.scrollWidth <= el.clientWidth));
      await confirmation.fill(direction + ' shop');
      await button(title).click();
      await page.getByText(/Provider and public site verified/).waitFor();
      await button('Close').click();
      await page.locator('.pm-hosting').getByText(expected, { exact: true }).waitFor();
      if (direction === 'ONLINE') await button('Switch project · demo-store').click();
      await project('demo-store').getByText(expected, { exact: true }).waitFor();
      if (direction === 'ONLINE') {
        await page.keyboard.press('Escape');
        await page.locator('.project-browser').waitFor({ state: 'hidden' });
      }
    }
    assert.deepEqual(actions, ['review', 'cancel', 'review', 'confirm', 'review', 'confirm']);
    // Simulate a provider completing a request while its acknowledgement is lost.
    await button('Bring online… demo-store.invalid').click();
    await page.getByLabel('Type ONLINE shop to confirm').fill('ONLINE shop');
    await button('Bring online').click();
    await page.getByText(/Could not verify the change/).waitFor();
    await button('Close').click();
    await button('Resolve change… demo-store.invalid').click();
    await page.getByRole('dialog', { name: 'Resolve change · demo-store' }).waitFor();
    const resolve = page.getByLabel('Type RESOLVE shop to confirm');
    await resolve.fill('RESOLVE shop');
    await resolve.press('Enter');
    await page.getByText('Inspection recorded. No change was sent.').waitFor();
    await button('Close').click();
    await button('Take offline… demo-store.invalid').waitFor();
    assert.deepEqual(actions.slice(-4), ['review', 'confirm', 'resolve', 'confirm']);
    await page.getByLabel('Find a project').fill('hostinger');
    assert.equal(await page.locator('.mc-project-choice:visible').count(), 2);
    await page.getByLabel('Find a project').fill('lab.invalid');
    assert.equal(await page.locator('.mc-project-choice:visible').count(), 2);
    await page.getByLabel('Find a project').fill('');
    const before = reads;
    await project('demo-store').click();
    await page.getByRole('heading', { name: 'demo-store', exact: true }).waitFor();
    await page.getByText('Repository details', { exact: true }).click();
    await page.getByText('example/demo-store', { exact: true }).waitFor();
    await page.getByText(/Catalog key “shop”/).waitFor();
    await button('Plan mission').first().click();
    assert.equal(await page.locator('dialog select').inputValue(), 'example/demo-store');
    assert.ok((await page.locator('dialog textarea').inputValue()).includes('demo-store'));
    await button('Cancel').click();
    const latency = await page.evaluate(() => {
      const samples = [];
      for (let i = 0; i < 33; i++) {
        const start = performance.now();
        document.querySelectorAll('.mc-project-choice')[i % 3].click();
        document.body.getBoundingClientRect();
        if (i >= 2) samples.push(performance.now() - start);
      }
      return samples.sort((a, b) => a - b)[29];
    });
    assert.ok(latency < 50);
    assert.equal(reads, before);
    assert.equal(batches, 1);
    await page.getByLabel('Find a project').fill('shop');
    assert.equal(await page.locator('.mc-project-choice:visible').count(), 1);
    await page.getByLabel('Find a project').fill('');
    await project('sample-web').click();
    await tab('Dependencies').click();
    await page.getByLabel('Record a dependency on').selectOption('portal');
    await button('Add link').click();
    await button('Remove').waitFor();
    await page.locator('.pm-jump').filter({ hasText: 'example/portal' }).click();
    await page.locator('.pm-jump').filter({ hasText: 'example/sample-web' }).click();
    await button('Remove').click();
    const review = page.getByRole('dialog', { name: 'Remove dependency link?' });
    await review.waitFor();
    assert.ok(await button('Cancel').evaluate((el) => el === document.activeElement));
    await page.keyboard.press('Escape');
    await review.waitFor({ state: 'detached' });
    await button('Remove').click();
    await button('Remove link').click();
    await review.waitFor({ state: 'detached' });
    await button('Remove').waitFor({ state: 'detached' });
    await ready();
    assert.equal(await button('Remove').count(), 0);
    await tab('Memory').click();
    await page.getByText('42 matching lessons').waitFor();
    assert.equal(await page.locator('.mc-lesson').count(), 20);
    await button('Next').click();
    await page.getByText('21–40 of 42').waitFor();
    await page.getByLabel('Search memory').fill('café 41');
    await page.getByText('1 matching lesson', { exact: true }).waitFor();
    await button('Accept').click();
    await page.locator('.mc-lesson .badge.success').waitFor();
    await page.getByLabel('Review status').selectOption('pending');
    await page.getByText('No matching lessons').waitFor();
    await page.getByLabel('Search memory').fill('');
    await button('+ Propose a lesson').click();
    await page.locator('dialog textarea').fill('Do a clean build <b>literal</b>');
    await button('Save proposal').click();
    await page.getByText('Do a clean build <b>literal</b>').waitFor();
    await button('Decline').first().click();
    await page.getByText('41 matching lessons').waitFor();
    await page.getByLabel('Review status').selectOption('rejected');
    await page.getByText('Do a clean build <b>literal</b>').waitFor();
    await menu.click();
    await button('Refresh GitHub').click();
    await ready();
    await page.waitForFunction(() => !document.querySelector('#project-options:popover-open'));
    await menu.click();
    await page.getByText(/Up to date/).waitFor();
    await page.keyboard.press('Escape');
    await page.setViewportSize({ width: 390, height: 844 });
    for (const name of ['Overview', 'Workflows', 'Dependencies', 'Memory']) {
      await tab(name).click();
      assert.ok(
        await page.evaluate(
          () =>
            document.documentElement.scrollWidth <= innerWidth &&
            document.querySelector('.main-shell').scrollWidth <= innerWidth,
        ),
        name + ' mobile overflow',
      );
    }
    await page.reload();
    await ready();
    assert.ok(await button(/^Switch project · /).evaluate(async (picker) => {
      const list = picker.popoverTargetElement;
      const toggled = new Promise(resolve => list.addEventListener('toggle', resolve, { once: true }));
      picker.click();
      const search = list.querySelector('input');
      search.focus();
      await toggled;
      const retained = document.activeElement === search;
      list.hidePopover();
      return retained;
    }), 'Opening the project picker moved focus away from search');
    await button(/^Switch project · /).click();
    await page.getByLabel('Find a project').fill('sample-web');
    await page.getByLabel('Find a project').press('ArrowDown');
    assert.ok(await project('sample-web').evaluate((el) => el === document.activeElement));
    await project('sample-web').click();
    await button('Switch project · sample-web').waitFor();
    assert.ok(await page.locator('.project-browser').isHidden());
    await tab('Memory').click();
    await page.getByLabel('Review status').selectOption('accepted');
    await page.getByText('Trial 41 · Café retry').waitFor();
    assert.deepEqual(errors, []);
    console.log(
      'Projects passed. Live control simulations, review, cancel, both directions, catalog refresh, aliases, blockers, dependencies, memory, approval, pagination, persistence and phone layout. Project switch p95 ' +
        latency.toFixed(2) +
        ' ms across 31 warm switches through layout.',
    );
  } finally {
    await browser.close();
  }
}
run().catch((e) => {
  console.error(e.message.replace(/#token=[A-Za-z0-9_-]+/g, '[private]'));
  process.exitCode = 1;
});
