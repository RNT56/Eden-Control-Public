// Browser checks with no real profiles, provider requests or SSH connections.
const { execFileSync } = require('node:child_process');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(
  process.argv[2] ? path.resolve(process.argv[2]) : '../pilot/node_modules/playwright',
);
const root = path.join(__dirname, '..'),
  out = path.join(root, '.local', 'view-check');

async function run() {
  process.umask(0o077);
  fs.mkdirSync(out, { mode: 0o700, recursive: true });
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1152, height: 760 }, reducedMotion: 'reduce' });
    page.setDefaultTimeout(12000);
    const errors = [];
    page.on('pageerror', (err) => errors.push(err.message));
    await page.addInitScript(() => {
      HTMLCanvasElement.prototype.getContext = () => null;
      Object.defineProperty(navigator, 'clipboard', {
        value: {
          writeText: async (value) => {
            window.testCopy = value;
          },
        },
      });
    });
    let connected = false,
      provider = false,
      confirmations = 0,
      ambiguous = false,
      reviewed;
    const catalog = Object.fromEntries(
      ['plans', 'regions', 'systems', 'keys'].map((k, i) => [
        k,
        [{ id: i + 1, name: ['Sample • #1', 'Sample city', 'Debian', 'Home key'][i] }],
      ]),
    );
    let pairing = false,
      paired = false,
      vendor = null,
      cancelled = 0;
    const paid = {
      regions: [{ id: 'sample1', name: 'Sample region' }],
      plans: [{ id: 'test-size', name: 'Test · 2 CPUs', disk: 40, arch: 'x86', quotes: { sample1: '9.9' } }],
      systems: [
        { id: '111', name: 'Ubuntu', arch: 'x86', disk: 10, regions: ['sample1'] },
        { id: '112', name: 'Wrong CPU', arch: 'arm', disk: 10, regions: ['sample1'] },
      ],
      keys: [{ id: '22', name: 'Sample public key' }],
      currency: 'EUR',
    };
    await page.route('**/*', async (route) => {
      const request = route.request(),
        url = new URL(request.url());
      if (url.hostname !== '127.0.0.1') {
        errors.push('Non-local request blocked');
        return route.abort();
      }
      const answer = (json) => route.fulfill({ json });
      if (url.pathname === '/api/connections') return answer({ state: 'disabled' });
      if (url.pathname === '/api/servers') {
        if (request.method() === 'GET')
          return answer({ enabled: true, hostinger: provider, pairing, vendor });
        const body = request.postDataJSON();
        if (ambiguous && body.action === 'status')
          return answer({
            state: 'idle',
            operations: [
              {
                operation: 'a'.repeat(32),
                label: 'sample-server',
                vendor: 'vultr',
                updated: 1700000000,
                outcome: 'unconfirmed',
              },
            ],
          });
        if (body.action === 'reconcile') {
          assert.deepEqual(body, {
            action: 'reconcile',
            operation: 'a'.repeat(32),
            label: 'sample-server',
            outcome: 'found',
            reference: 'order-99',
          });
          ambiguous = false;
          return answer({ state: 'recorded' });
        }
        if (body.action === 'invite') {
          assert.equal(pairing, true);
          assert.deepEqual(body, {
            action: 'invite',
            vendor: 'hardware',
            mode: 'install',
            label: 'Test node',
            labels: false,
          });
          return answer({
            command: 'fictional · no remote action',
            id: 'fixture',
            expires: Math.floor(Date.now() / 1000) + 600,
          });
        }
        if (body.action === 'watch') {
          if (body.id === 'first-boot') return answer({ state: 'waiting' });
          paired = true;
          return answer({ state: 'done', host: 'server-node-demo', label: 'Test node' });
        }
        if (body.action === 'cancel') {
          assert.equal(body.id, 'first-boot');
          cancelled++;
          return answer({ state: 'cancelled' });
        }
        if (body.action === 'catalog') return answer(body.vendor ? paid : catalog);
        if (body.action === 'review') {
          reviewed = body.values;
          if (reviewed.kind === 'revoke')
            return answer({
              state: 'review',
              ticket: 'one-time-test',
              plan: { kind: 'revoke', label: 'Test node', host: 'server-node-demo' },
            });
          if (reviewed.kind === vendor)
            return answer({
              state: 'review',
              ticket: 'paid-test',
              plan: {
                ...reviewed,
                cost: 'EUR 9.90/month',
                selection: Object.fromEntries(
                  ['regions', 'plans', 'systems', 'keys'].map((k) => [k, paid[k][0]]),
                ),
              },
            });
          const plan =
            reviewed.kind === 'ssh'
              ? reviewed
              : {
                  kind: 'hostinger',
                  selection: Object.fromEntries(Object.entries(catalog).map(([k, v]) => [k, v[0]])),
                };
          return answer({ state: 'review', plan, ticket: 'one-time-test' });
        }
        if (body.action === 'confirm') {
          if (reviewed.kind === 'revoke') {
            paired = false;
            return answer({ state: 'revoked', label: 'Test node' });
          }
          if (reviewed.kind === vendor) {
            assert.deepEqual(body, { action: 'confirm', ticket: 'paid-test', charge: 'sample-server' });
            confirmations++;
            return answer({
              state: 'created',
              reference: 'fixture',
              vendor,
              label: 'sample-server',
              pair: reviewed.auto ? 'first-boot' : null,
            });
          }
          assert.deepEqual(body, { action: 'confirm', ticket: 'one-time-test' });
          confirmations++;
          if (reviewed.kind === 'hostinger') return answer({ state: 'provisioned', hostname: 'new.example' });
          connected = true;
          return answer({ state: 'starting', message: 'Simulating first observation' });
        }
        return answer(
          connected ? { state: 'done', label: 'Sample node', host: 'server-sample-node' } : { state: 'idle' },
        );
      }
      if (url.pathname === '/api/state') {
        const response = await route.fetch();
        assert.equal(response.status(), 200);
        const state = await response.json();
        if (paired)
          state.hosts.push({
            id: 'server-node-demo',
            hostname: 'Test node',
            source: 'paired',
            provider: 'Home server',
            health: 'healthy',
            at: Math.floor(Date.now() / 1000),
            system_name: 'Linux',
            fleet: { containers: [] },
          });
        if (connected)
          state.hosts.push({
            id: 'server-sample-node',
            hostname: 'Sample node',
            health: 'healthy',
            at: Math.floor(Date.now() / 1000),
            system_name: 'Linux',
            fleet: { containers: [] },
          });
        return route.fulfill({ response, json: state });
      }
      if (request.method() !== 'GET' && url.pathname !== '/api/session') {
        errors.push('Unapproved operator request');
        return route.abort();
      }
      return route.continue();
    });
    const click = (key) => page.locator('#server-setup [data-do="' + key + '"]').click();
    const shot = (name) => page.screenshot({ path: path.join(out, 'setup-' + name + '.png') });
    const modal = page.locator('#server-setup');
    await page.goto(
      execFileSync('python3', ['-m', 'console.server', '--link'], { cwd: root, encoding: 'utf8' }).trim(),
    );
    await page.locator('#world-loading').waitFor({ state: 'hidden' });
    await page.locator('#add-server').click();
    await modal.locator('[data-do=hardware]').waitFor();
    assert.doesNotMatch(await modal.innerText(), /local VM|Lima|this computer|virtual machine/i);
    await page.keyboard.press('Meta+k');
    assert.equal(await page.locator('dialog[open]').count(), 1);
    assert.ok(await modal.isVisible());
    await shot('choices');
    await click('pair');
    assert.match(await modal.innerText(), /Enrollment is off/);
    assert.equal(await modal.locator('textarea').count(), 0);
    await shot('off');
    await click('home');
    await click('new');
    assert.equal(await modal.locator('a').count(), 0);
    assert.equal(await modal.locator('[data-vendor]').count(), 4);
    assert.equal(await modal.locator('[data-vendor][aria-pressed=true]').count(), 0);
    assert.equal(await modal.locator('[data-do=catalog]').count(), 0);
    assert.match(await modal.innerText(), /Choose a provider/);
    await modal.locator('[data-vendor=hetzner]').click();
    assert.equal(await modal.locator('a').count(), 2);
    assert.equal(await modal.locator('[data-vendor=hetzner]').getAttribute('aria-pressed'), 'true');
    await shot('vendors');
    assert.equal(await modal.locator('[data-do=catalog]').count(), 0);
    await click('home');
    await page.setViewportSize({ width: 390, height: 844 });
    await click('hardware');
    await page.fill('[name="target"]', 'deploy@server.example');
    await page.fill('[name="label"]', 'Sample node');
    await modal.locator('[data-kind=remote]').click();
    assert.equal(await modal.locator('[name=target]').inputValue(), 'deploy@server.example');
    await modal.locator('[data-kind=hardware]').click();
    assert.equal(await modal.locator('[name=label]').inputValue(), 'Sample node');
    await shot('pi');
    await modal.locator('button[type="submit"]').click();
    await modal.locator('[data-do=confirm]').waitFor();
    assert.equal(confirmations, 0);
    assert.deepEqual(reviewed, {
      kind: 'ssh',
      label: 'Sample node',
      target: 'deploy@server.example',
      labels: false,
    });
    await click('edit');
    assert.equal(await page.inputValue('[name="label"]'), 'Sample node');
    await modal.locator('button[type="submit"]').click();
    await click('confirm');
    await page.waitForSelector('#environment[data-focused="host:server-sample-node"]');
    assert.equal(await page.locator('#atlas [data-station^="host:"]').count(), 2);
    await page.keyboard.press('Escape');
    provider = true;
    await page.locator('#add-server').click();
    await click('new');
    assert.equal(await modal.locator('[data-vendor=hostinger]').getAttribute('aria-pressed'), 'true');
    await click('catalog');
    for (const [key, items] of Object.entries(catalog))
      await modal.locator('[name="' + key + '"]').selectOption(String(items[0].id));
    await modal.locator('button[type="submit"]').click();
    await modal.locator('[data-do=confirm]').waitFor();
    assert.equal(confirmations, 1);
    assert.deepEqual(reviewed, { kind: 'hostinger', plans: 1, regions: 2, systems: 3, keys: 4 });
    await click('confirm');
    await click('remote');
    assert.equal(await page.inputValue('[name="target"]'), 'root@new.example');
    await page.keyboard.press('Escape');
    assert.equal(confirmations, 2);
    pairing = true;
    provider = false;
    await page.locator('#add-server').click();
    await click('pair');
    await modal.locator('[name=label]').fill('Test node');
    await shot('pair');
    await modal.locator('button[type=submit]').click();
    await modal.locator('[data-do=copy]').waitFor();
    assert.equal(await modal.locator('textarea').isVisible(), false);
    await click('copy');
    assert.equal(await page.evaluate(() => window.testCopy), 'fictional · no remote action');
    await shot('waiting');
    await page.waitForSelector('#environment[data-focused="host:server-node-demo"]');
    await page.locator('.device-access > summary').click();
    await page.locator('.device-access details summary').click();
    assert.equal(await page.locator('.device-access code').count(), 2);
    await page.locator('[data-revoke]').click();
    await click('confirm');
    await page.waitForSelector('#atlas [data-station="host:server-node-demo"]', { state: 'detached' });
    for (const id of ['hetzner', 'digitalocean', 'vultr']) {
      vendor = id;
      await page.locator('#add-server').click();
      await click('new');
      assert.equal(await modal.locator('[data-vendor=' + id + ']').getAttribute('aria-pressed'), 'true');
      await click('catalog');
      await modal.locator('[name=label]').fill('sample-server');
      for (const field of ['regions', 'plans', 'systems', 'keys'])
        await modal.locator('[name="' + field + '"]').selectOption(paid[field][0].id);
      assert.equal(await modal.locator('[name=systems] option').count(), 2);
      assert.equal(await modal.locator('[name=auto]').isChecked(), false);
      if (id === 'hetzner') {
        await modal.locator('[name=auto]').check();
        await shot('cloud-plan');
      }
      await modal.locator('button[type=submit]').click();
      await modal.locator('[name=charge]').waitFor();
      if (id === 'hetzner') {
        assert.match(await modal.innerText(), /cloud-init/);
        await shot('review');
      }
      await modal.locator('[name=charge]').fill('wrong');
      assert.equal(await modal.locator('[name=charge]').evaluate((input) => input.checkValidity()), false);
      await modal.locator('[name=charge]').fill('sample-server');
      await modal.locator('button[type=submit]').click();
      if (id === 'hetzner') {
        await modal.locator('[data-do=cancel]').waitFor();
        assert.equal(await modal.locator('textarea').count(), 0);
        await click('cancel');
        await modal.locator('[data-do=new]').waitFor();
      } else await modal.locator('#setup-title').getByText('Server requested').waitFor();
      await page.keyboard.press('Escape');
    }
    ambiguous = true;
    await page.locator('#add-server').click();
    await modal.locator('[data-order]').waitFor();
    assert.equal(await modal.locator('[data-do=new]').count(), 0);
    await modal.locator('[data-order]').click();
    await modal.locator('[name=outcome]').selectOption('absent');
    assert.equal(await modal.locator('[name=reference]').evaluate((el) => el.required), false);
    await modal.locator('[name=label]').fill('wrong');
    assert.equal(await modal.locator('[name=label]').evaluate((el) => el.checkValidity()), false);
    await modal.locator('[name=outcome]').selectOption('found');
    assert.ok(await modal.locator('[name=reference]').evaluate((el) => el.required));
    await modal.locator('[name=reference]').fill('order-99');
    await modal.locator('[name=label]').fill('sample-server');
    await modal.locator('button[type=submit]').click();
    await modal.locator('[data-do=new]').waitFor();
    assert.equal(ambiguous, false);
    assert.equal(confirmations, 5);
    assert.equal(cancelled, 1);
    assert.deepEqual(errors, []);
    console.log(
      'Setup passed. Mocked one-command pairing, revoke, SSH, four providers, pricing, confirmation, mobile and focus.',
    );
  } finally {
    await browser.close();
  }
}
run().catch((error) => {
  console.error(error.message.replace(/#token=[A-Za-z0-9_-]+/g, '[private]'));
  process.exitCode = 1;
});
