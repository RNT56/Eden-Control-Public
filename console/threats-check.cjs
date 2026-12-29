// Local UI only. Threat and inventory responses are fictional. Reject every operator mutation.
const { execFileSync } = require('node:child_process');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(
  process.argv[2] ? path.resolve(process.argv[2]) : '../pilot/node_modules/playwright',
);
const root = path.join(__dirname, '..'),
  out = path.join(root, '.local/view-check');
const now = () => Math.floor(Date.now() / 5000) * 5;
const nodes = ['server-sample-a', 'server-sample-b'];
const hosts = () =>
  nodes.map((id, i) => ({
    id,
    hostname: i ? 'Test node (sample)' : 'Coordinator (sample)',
    source: 'ssh',
    mode: 'read-only',
    at: now(),
    health: 'healthy',
    system_name: 'Linux',
    fleet: {
      at: now(),
      complete: true,
      containers: Array.from({ length: i ? 2 : 6 }, (_, j) => ({
        id: 'sample' + (j + 1),
        label: ['Web', 'Store', 'Queue', 'API', 'Cache', 'Mail'][j],
        kind: j === 2 || (i && j === 1) ? 'service' : 'container',
        health: j === 4 ? 'unhealthy' : 'healthy',
        usage: {},
        limits: {},
        engine: 'docker',
        instance: String(j + 1).padStart(12, '0'),
      })),
    },
  }));
function data(level) {
  const at = now();
  const state = ['stale', 'unreadable', 'off'].includes(level) ? level : 'live';
  const counts = [
    level === 'high' ? 25 : 7,
    63,
    level === 'high' ? 1 : 0,
    0,
    10,
    1,
    level === 'critical' ? 1 : 0,
  ];
  const history = Array.from({ length: 44 }, (_, i) => [
    Math.floor((at - 1) / 60) * 60 - (43 - i) * 60,
    i < 40 ? i % 9 : 25,
    i % 2 ? 7 : i + 5,
    0,
    0,
    i % 5,
    0,
    0,
    12,
  ]);
  return {
    at,
    allowed: true,
    retention: 10800,
    watch: [5, 30, 1, 3, 15, 5, 1],
    high: [15, 150, 3, 8, 60, 20, 1],
    hosts: {
      [nodes[0]]: {
        level: state === 'live' ? level : 'unknown',
        at: state === 'stale' ? at - 40 : at,
        state,
        coverage: [2, 3, 2, 3],
        limited: false,
        counts,
        history,
      },
      [nodes[1]]: { level: 'unknown', state: 'off' },
    },
  };
}

async function run() {
  process.umask(0o077);
  fs.mkdirSync(out, { mode: 0o700, recursive: true });
  const browser = await chromium.launch({
    headless: true,
    args: ['--enable-unsafe-swiftshader', '--use-angle=swiftshader'],
  });
  const errors = [],
    queries = [],
    actions = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1300, height: 840 }, reducedMotion: 'reduce' });
    page.setDefaultTimeout(75000);
    page.on('pageerror', (err) => errors.push(err.message));
    page.on('console', (msg) => {
      if (msg.type() === 'error' && /shader|webgl/i.test(msg.text())) errors.push('WebGL shader error');
    });
    let responsePlan,
      early = 0,
      hold = 0;
    const changes = [],
      mitigationChanges = [];
    let remoteReview = null;
    let defense = { state: 'idle' };
    const profiles = () =>
      Object.fromEntries(
        Object.entries({
          login: 'release.service',
          sudo: 'privileged-build.service',
          ssh: 'sshd',
          web: 'nginx-http-auth',
          rate: 'nginx-limit-req',
          firewall: 'edge-drop',
          bans: 'repeat',
        }).map(([kind, target]) => {
          const job = target.endsWith('.service');
          return [
            kind,
            {
              kind,
              target,
              before: job ? 0 : 600,
              after: job ? 0 : 900,
              auto: kind !== 'bans',
              bans: !job,
              can_apply: level === 'critical' ? kind === 'login' : kind === 'ssh',
              can_arm: kind !== 'bans',
              safe: true,
              coverage: true,
            },
          ];
        }),
      );
    const ready = () => ({
      state: 'ready',
      plans: profiles(),
      kind: level === 'critical' ? 'login' : 'ssh',
      revision: 'one',
      before: 600,
      after: 900,
      auto: true,
      bans: true,
      checked_at: now(),
      until: now() + 120,
      can_apply: true,
      can_arm: true,
      streak: 0,
    });
    let level = 'high',
      empty = false;
    const shot = (name) => page.screenshot({ path: path.join(out, 'threats-' + name + '.png') });
    await page.route('**/*', async (route) => {
      const rq = route.request(),
        url = new URL(rq.url());
      if (url.hostname !== '127.0.0.1') {
        errors.push('External request');
        return route.abort();
      }
      if (url.pathname === '/api/mitigation') {
        assert.equal(rq.method(), 'POST');
        assert.ok(rq.headers()['x-eden-csrf']);
        const body = rq.postDataJSON();
        if (body.action !== 'confirm') assert.equal(body.host, nodes[0]);
        if (body.action === 'review') {
          assert.equal(body.revision, defense.revision);
          const approval = Object.values(defense.plans).filter((p) =>
            body.kind === 'any' ? p.can_arm : body.kind === p.kind,
          );
          assert.ok(approval.length);
          remoteReview = {
            ...body,
            approval,
            state: 'review',
            ticket: 'fictional-host',
            expires: now() + 60,
            before: 600,
            after: 900,
          };
          return route.fulfill({ json: remoteReview });
        }
        if (body.action === 'check') defense = ready();
        else if (body.action === 'confirm') {
          assert.deepEqual(body, { action: 'confirm', ticket: remoteReview.ticket, recovery: true });
          const arm = remoteReview.change === 'arm';
          mitigationChanges.push(remoteReview.change);
          defense = {
            ...ready(),
            revision: 'two',
            kind: remoteReview.approval[0].kind,
            chosen: remoteReview.approval.map((p) => p.kind),
            applied_at: now(),
            baseline: remoteReview.kind === 'login' ? 1 : 25,
            state: arm ? 'armed' : 'active',
            until: now() + (arm ? 3600 : 900),
            mode: arm ? 'auto' : 'apply',
            can_arm: false,
            can_apply: false,
          };
          remoteReview = null;
        } else {
          assert.deepEqual(body, { action: 'stop', revision: 'two', host: nodes[0] });
          mitigationChanges.push('stop');
          defense = { ...defense, state: defense.state === 'armed' ? 'stopped' : 'restored' };
        }
        return route.fulfill({ json: { state: 'queued' } });
      }
      if (url.pathname === '/api/response') {
        assert.equal(rq.method(), 'POST');
        assert.ok(rq.headers()['x-eden-csrf']);
        const body = rq.postDataJSON();
        if (body.action === 'review') {
          assert.equal(body.host, body.change === 'release' ? '' : nodes[0]);
          responsePlan = {
            state: 'review',
            ticket: 'fictional',
            host: body.host,
            change: body.change,
            seconds: 900,
            expires: now() + 60,
            watch: body.change === 'early' ? [3, 15, 1, 2, 8, 3, 1] : data(level).watch,
          };
          return route.fulfill({ json: responsePlan });
        }
        assert.deepEqual(body, { action: 'confirm', ticket: responsePlan.ticket });
        const { host, change } = responsePlan;
        if (change === 'early') early = now() + 900;
        if (change === 'normal') early = 0;
        if (change === 'hold') hold = now() + 900;
        if (change === 'release') hold = 0;
        changes.push(change);
        responsePlan = null;
        return route.fulfill({ json: { host, change, state: 'applied' } });
      }
      if (url.pathname === '/api/threats') {
        if (rq.method() === 'POST') {
          assert.ok(rq.headers()['x-eden-csrf']);
          const body = rq.postDataJSON();
          assert.equal(body.host, nodes[0]);
          actions.push(body.action);
          if (body.action === 'clear') empty = true;
          if (body.action === 'disable') level = 'off';
          if (body.action === 'enable') level = 'watch';
        }
        const value = data(level);
        value.hosts[nodes[0]].defense = defense;
        value.hosts[nodes[1]].defense = { state: 'idle' };
        value.setup_hold = hold;
        if (early)
          Object.assign(value.hosts[nodes[0]], { watch: [3, 15, 1, 2, 8, 3, 1], early_until: early });
        const history = url.searchParams.get('history');
        if (rq.method() === 'GET') {
          queries.push(history);
          if (history !== nodes[0]) delete value.hosts[nodes[0]].history;
        }
        if (empty) value.hosts[nodes[0]].history = [];
        return route.fulfill({ json: value });
      }
      if (rq.method() !== 'GET' && url.pathname !== '/api/session') {
        errors.push('Unexpected request');
        return route.abort();
      }
      if (url.pathname === '/api/connections') return route.fulfill({ json: { state: 'disabled' } });
      if (url.pathname === '/api/state') {
        const response = await route.fetch();
        const state = await response.json();
        state.hosts = hosts();
        state.host = state.hosts[0];
        return route.fulfill({ response, json: state });
      }
      return route.continue();
    });
    await page.goto(
      execFileSync('python3', ['-m', 'console.server', '--link'], { cwd: root, encoding: 'utf8' }).trim(),
    );
    const click = (id) => page.locator('[data-guard="' + id + '"]').click();
    const panel = page.locator('#inspector');
    await page.waitForSelector('#world-loading', { state: 'hidden' });
    await page.waitForSelector('#scene-guard[data-risk=high]');
    await page.waitForSelector('#world[data-islands="2"]', { state: 'attached' });
    assert.equal(await page.locator('.station-label[data-risk=high]').count(), 1);
    assert.equal(await page.locator('#atlas [data-station][data-risk=high]').count(), 1);
    assert.ok(queries.length && queries.every((id) => id === null));
    const firstNode = page.locator('#atlas [data-island="server-sample-a"]');
    const secondNode = page.locator('#atlas [data-island="server-sample-b"]');
    const lights = (area) =>
      area
        .locator('[data-box] .guard-bank')
        .evaluateAll((lamps) => lamps.filter((item) => getComputedStyle(item).display !== 'none').length);
    assert.equal(await lights(firstNode), 6);
    assert.equal(await lights(secondNode), 0);
    await shot('world');
    await page.locator('#scene-guard').click();
    await panel.locator('.guard-summary[data-risk=high]').waitFor();
    await panel.locator('.guard-plot').waitFor();
    assert.equal(queries.at(-1), nodes[0]);
    assert.match(await panel.innerText(), /SSH failures · 25 in 60s/);
    await page.mouse.move(42, 98);
    await shot('live');
    await panel.locator('[data-step="0"] summary').click();
    await panel.locator('.guard-handoff').waitFor();
    assert.match(await panel.locator('.guard-plans').innerText(), /Linux · Docker/);
    await panel.locator('.guard-plans').evaluate((n) => {
      const owner = n.closest('#inspector');
      owner.scrollTop += n.getBoundingClientRect().top - owner.getBoundingClientRect().top - 12;
    });
    await shot('response');
    await click('respond-early');
    await panel.locator('.guard-review').waitFor();
    await panel.locator('.guard-review').evaluate((n) => {
      const owner = n.closest('#inspector');
      owner.scrollTop += n.getBoundingClientRect().top - owner.getBoundingClientRect().top - 125;
    });
    await shot('review');
    assert.match(await panel.locator('.guard-review').innerText(), /High and Critical stay unchanged/);
    await click('respond-cancel');
    assert.deepEqual(changes, []);
    for (const change of ['early', 'normal', 'hold', 'release']) {
      await click('respond-' + change);
      await panel.locator('.guard-review').waitFor();
      await click('respond-confirm');
      await panel.getByText(/Change confirmed/).waitFor();
    }
    assert.deepEqual(changes, ['early', 'normal', 'hold', 'release']);
    await click('mitigate-check');
    await click('mitigate-apply');
    const approve = panel.locator('[data-guard="mitigate-confirm"]');
    await approve.waitFor();
    assert.ok(await approve.isDisabled());
    await click('mitigate-cancel');
    assert.deepEqual(mitigationChanges, []);
    await click('mitigate-apply');
    await panel.locator('[data-recovery]').check();
    await panel.locator('.guard-defense').evaluate((n) => n.scrollIntoView({ block: 'center' }));
    await shot('approval');
    await approve.click();
    await panel.locator('.guard-defense[data-phase=active]').waitFor();
    assert.match(await page.locator('#world-status').innerText(), /SSH · Verified/);
    assert.match(await panel.locator('.guard-defense').innerText(), /SSH and duration verified/);
    await shot('verified');
    await click('mitigate-stop');
    await panel.locator('.guard-defense[data-phase=restored]').waitFor();
    await click('mitigate-check');
    await click('mitigate-arm');
    await panel.locator('[data-recovery]').check();
    await approve.click();
    await panel.locator('.guard-defense[data-phase=armed]').waitFor();
    await click('mitigate-stop');
    await panel.locator('.guard-defense[data-phase=stopped]').waitFor();
    assert.deepEqual(mitigationChanges, ['apply', 'stop', 'arm', 'stop']);
    await click('mitigate-check');
    const picker = panel.locator('[data-guard=mitigate-select]');
    await picker.waitFor();
    assert.equal(await picker.locator('option').count(), 8);
    await picker.selectOption('web');
    assert.match(await panel.locator('.guard-defense').innerText(), /nginx-http-auth/);
    assert.equal(await panel.locator('[data-guard=mitigate-apply]').count(), 0);
    await picker.selectOption('any');
    await click('mitigate-arm');
    await approve.waitFor();
    assert.equal(await panel.locator('.defense-review li').count(), 6);
    assert.doesNotMatch(await panel.locator('.defense-review').innerText(), /repeat/);
    await panel.locator('[data-recovery]').check();
    await approve.click();
    await panel.locator('.guard-defense[data-phase=armed]').waitFor();
    assert.equal(await panel.locator('.defense-armed li').count(), 6);
    await panel.locator('.guard-defense').evaluate((n) => n.scrollIntoView({ block: 'center' }));
    await shot('automatic');
    await click('mitigate-stop');
    await panel.locator('.guard-defense[data-phase=stopped]').waitFor();
    await click('range-180');
    assert.equal(await panel.locator('.guard-plot rect').count(), 60);
    await panel.locator('input').focus();
    await page.keyboard.press('ArrowLeft');
    assert.match(await panel.locator('output').innerText(), /SSH failures/);
    await click('host-server-sample-b');
    assert.match(await panel.innerText(), /Start monitoring/);
    await click('test-watch');
    assert.match(await panel.innerText(), /Example response/);
    assert.equal(await panel.locator('.guard-controls').count(), 0);
    assert.equal(await panel.locator('[data-guard^=mitigate]').count(), 0);
    assert.equal(await lights(secondNode), 2);
    assert.equal(await secondNode.getAttribute('data-preview'), '');
    assert.equal(await secondNode.getAttribute('data-signal'), 'watch');
    assert.equal(await page.locator('#scene-guard').getAttribute('data-risk'), 'high');
    assert.equal(await page.locator('[data-guard="enable"]').count(), 0);
    assert.deepEqual(actions, []);
    await click('host-server-sample-a');
    assert.equal(await lights(secondNode), 0);
    level = 'critical';
    await page.waitForSelector('.guard-summary[data-risk=critical]');
    assert.equal(await panel.locator('.guard-plans details').first().getAttribute('data-step'), '6');
    assert.equal(await panel.locator('.guard-handoff').count(), 0);
    await panel.evaluate((n) => {
      n.scrollTop = 0;
    });
    assert.match(await panel.innerText(), /Verify that session/);
    await page.locator('#scene-theme').click();
    await page.mouse.move(42, 98);
    await shot('critical');
    await page.locator('#scene-theme').click();
    await panel.locator('[data-close]').click();
    await page.locator('#mode-flat').click();
    await page.waitForSelector('#environment[data-view=flat]');
    await page.locator('#atlas [data-station="host:server-sample-a"] .guard-orbit').waitFor();
    await page.mouse.move(42, 98);
    await shot('flat');
    assert.equal(
      await firstNode.locator('.guard-master').evaluate((l) => getComputedStyle(l).animationName),
      'none',
    );
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    await page.waitForFunction(
      () =>
        getComputedStyle(document.querySelector('[data-signal=critical] .guard-master')).animationName ===
        'guard-breathe',
    );
    await page.locator('#scene-motion').click();
    assert.equal(
      await firstNode.locator('.guard-master').evaluate((l) => getComputedStyle(l).animationName),
      'none',
    );
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.locator('#scene-motion').click();
    await firstNode.locator('[data-box]').first().hover();
    await page
      .locator('#world-tooltip')
      .getByText(/Host · Threats · Critical/)
      .waitFor();
    await firstNode.locator('[data-box]').first().click();
    await panel.locator('.guard-chip').getByText('Critical', { exact: true }).waitFor();
    assert.match(await panel.locator('.guard-chip').innerText(), /Host threats/);
    await panel.locator('.guard-chip').click();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('#scene-theme').click();
    await shot('phone');
    await click('mitigate-check');
    await click('mitigate-apply');
    await approve.waitFor();
    assert.match(await panel.locator('.defense-review').innerText(), /release.service/);
    assert.match(
      await panel.locator('.defense-review').innerText(),
      /Running work and login sessions continue/,
    );
    await panel.locator('.guard-defense').evaluate((n) => n.scrollIntoView({ block: 'center' }));
    await shot('login-review');
    for (const width of [320, 375, 390, 430]) {
      await page.setViewportSize({ width, height: 844 });
      const ok = await page.evaluate(() => {
        const menu = document.querySelector('#mode-switch').getBoundingClientRect();
        const right = document.querySelector('#world-actions').getBoundingClientRect();
        const left = document.querySelector('#world-brand').getBoundingClientRect();
        const panel = document.querySelector('#inspector');
        return (
          menu.right <= right.left + 1 &&
          left.right <= menu.left + 1 &&
          panel.scrollWidth <= panel.clientWidth + 1
        );
      });
      assert.ok(ok, 'control overlap at ' + width);
    }
    await panel.locator('[data-recovery]').check();
    await approve.click();
    await panel.locator('.guard-defense[data-phase=active]').waitFor();
    assert.match(await panel.locator('.guard-defense').innerText(), /job hold verified/);
    level = 'stale';
    await panel.locator('.guard-summary').getByText(/Stale/).waitFor();
    await click('mitigate-stop');
    await panel.locator('.guard-defense[data-phase=restored]').waitFor();
    assert.match(await panel.locator('.guard-defense').innerText(), /hold removed/);
    assert.equal(await panel.locator('.guard-plans,.guard-controls:not(.guard-defense)').count(), 0);
    assert.equal(await panel.locator('[data-guard=mitigate-apply],[data-guard=mitigate-arm]').count(), 0);
    assert.equal(await panel.locator('[data-guard=mitigate-check]').count(), 1);
    assert.equal(await page.locator('[data-station][data-risk]').count(), 0);
    assert.equal(await lights(firstNode), 0);
    assert.equal(await page.locator('.guard-line').count(), 0);
    await click('clear');
    assert.equal(await panel.locator('[data-guard=yes]').textContent(), 'Clear history');
    await click('yes');
    await page.waitForSelector('.guard-chart', { state: 'detached' });
    level = 'unreadable';
    await panel.getByText('No log access', { exact: true }).first().waitFor();
    await click('disable');
    assert.equal(await panel.locator('[data-guard=yes]').textContent(), 'Stop monitoring');
    await click('yes');
    await panel.locator('[data-guard=enable]').waitFor();
    await click('test-critical');
    assert.equal(await page.locator('#scene-guard').getAttribute('data-risk'), 'unknown');
    assert.equal(await lights(firstNode), 6);
    assert.equal(await lights(secondNode), 0);
    await shot('preview-phone');
    await click('test-stop');
    assert.equal(await lights(firstNode), 0);
    await click('enable');
    await page.waitForSelector('.guard-summary[data-risk=watch]');
    assert.deepEqual(actions, ['clear', 'disable', 'enable']);
    assert.ok(queries.includes(nodes[1]));
    assert.ok(queries.every((id) => id === null || nodes.includes(id)));
    assert.deepEqual(errors, []);
    console.log(
      'Private threat UI passed. Synthetic responses, control reviews, reversal, preview, stale, both views, history, mobile and opt-in verified.',
    );
  } finally {
    await browser.close();
  }
}
run().catch((error) => {
  console.error(error.message.replace(/#token=[A-Za-z0-9_-]+/g, '[private]'));
  process.exitCode = 1;
});
