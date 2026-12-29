// The observer stays read-only. Responses require a separate local review.
import { propose, recommendations, controlPanel } from './response.js';
import { canReview, defenseStatus, mitigationPanel } from './mitigation.js';
const escape = (value) => window.Eden.escape(String(value ?? ''));
const tones = { quiet: '#179276', watch: '#d68b1a', high: '#e35332', critical: '#df3157' };
const levels = { quiet: 'Below thresholds', watch: 'Watch', high: 'High', critical: 'Critical' };
const states = {
  off: 'Off',
  waiting: 'Connecting',
  unavailable: 'Disconnected',
  unreadable: 'No log access',
  unconfirmed: 'No confirmed source',
  stale: 'Stale',
  unsupported: 'Unavailable',
  live: 'Live',
};
const rank = { unknown: 0, quiet: 1, watch: 2, high: 3, critical: 4 };
const names = [
  'SSH failures',
  'Firewall blocks',
  'Fail2ban bans',
  'Sudo denials',
  'Web 401 / 403',
  'Web 429',
  'SSH login after failures',
];
const sources = ['Authentication', 'Firewall', 'Fail2ban', 'Web access'];
const family = [0, 1, 2, 0, 3, 3, 0];
const coverage = ['No access', 'Journal · unconfirmed', 'Journal · observed', 'Local log'];
const integers = (values, size) =>
  Array.isArray(values) && values.length === size && values.every((n) => Number.isSafeInteger(n) && n >= 0);
function validSnapshot(data) {
  if (
    !data?.hosts ||
    typeof data.hosts !== 'object' ||
    Array.isArray(data.hosts) ||
    !Number.isSafeInteger(data.at) ||
    typeof data.allowed !== 'boolean' ||
    (data.setup_hold !== undefined && !Number.isSafeInteger(data.setup_hold)) ||
    !integers(data.watch, 7) ||
    !integers(data.high, 7) ||
    data.watch.includes(0) ||
    data.high.includes(0)
  )
    return false;
  for (const row of Object.values(data.hosts)) {
    if (!row || !Object.hasOwn(states, row.state)) return false;
    if (
      row.early_until !== undefined &&
      (!Number.isSafeInteger(row.early_until) || !integers(row.watch, 7) || row.watch.includes(0))
    )
      return false;
    if (row.state === 'off' && row.level === 'unknown') continue;
    if (!integers(row.coverage, 4) || row.coverage.some((v) => v > 3) || !Number.isSafeInteger(row.at))
      return false;
    if (row.state === 'live') {
      if (
        !data.allowed ||
        !Object.hasOwn(levels, row.level) ||
        !integers(row.counts, 7) ||
        !row.coverage.some((v) => v >= 2)
      )
        return false;
    } else if (row.level !== 'unknown') return false;
    if (
      row.history !== undefined &&
      (!Array.isArray(row.history) ||
        row.history.length > 181 ||
        !row.history.every((minute) => integers(minute, 9) && minute[8] <= 12))
    )
      return false;
  }
  return true;
}
const advice = [
  'Check whether an expected client is retrying. Review sign-in records on the server.',
  'The firewall recorded blocked packets. Check whether service availability changed.',
  'Fail2ban reported bans. Check the responsible jail and its service on the server.',
  'Review administrative activity with the server owner.',
  'Check for rejected sessions or a client with incorrect access settings.',
  'Review request volume and rate limits on the server.',
  'SSH accepted a login after five or more failures from one origin within a minute. Verify that session with its owner now. A shared network can produce this pattern.',
];
const clock = (at, seconds = false) =>
  new Date(at * 1000).toLocaleTimeString('en-GB', {
    hour: '2-digit',
    minute: '2-digit',
    ...(seconds ? { second: '2-digit' } : {}),
  });
const shield =
  '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2.5 20 6v5c0 5-4 9-8 10.5C8 20 4 16 4 11V6Z"/><path d="M7.5 12h2.3l1.5-3.5 2.1 7 1.3-3.5h2"/></svg>';
const action = (id, label, primary = false) =>
  `<button type="button" class="${primary ? 'guard-primary' : ''}" data-guard="${id}">${escape(label)}</button>`;

export function createThreats({ inspector, button, hosts, active, select, paint, sections = () => '' }) {
  let snapshot,
    target = '',
    range = 30,
    busy = false,
    pending = null,
    nextPoll = 0,
    expiry = 0,
    preview = null,
    previewTimer = 0,
    previousSignals = '',
    prompt = '',
    review = null,
    defenseNote = '',
    selection = null,
    result = '',
    failure = '',
    version = 0,
    lastOK = 0;
  let points = [],
    cursor = 0,
    previousView = '';
  button.innerHTML = shield;
  const get = (id) => {
    const row = snapshot?.hosts?.[id];
    if (!row) return { state: snapshot ? 'unsupported' : 'waiting', level: 'unknown' };
    if (
      row.state === 'live' &&
      (!lastOK ||
        !Number.isInteger(row.at) ||
        Date.now() / 1000 - row.at > 25 ||
        row.at > Date.now() / 1000 + 5)
    )
      return { ...row, level: 'unknown', state: 'stale', counts: null };
    if (row.early_until && row.early_until * 1000 <= Date.now()) {
      const fall = row.level === 'watch' && !row.counts.some((n, i) => n >= snapshot.watch[i]);
      return { ...row, early_until: 0, watch: snapshot.watch, level: fall ? 'quiet' : row.level };
    }
    return row;
  };
  const hot = (row) => row.state === 'live' && rank[row.level] >= 2;
  const defense = (id) => defenseStatus(get(id));
  const title = (row) =>
    [row.state === 'live' ? levels[row.level] : states[row.state], defenseStatus(row)]
      .filter(Boolean)
      .join(' · ');
  const ordered = () => [...hosts()].sort((a, b) => rank[get(b.id).level] - rank[get(a.id).level]);
  const chosen = () => hosts().find((h) => h.id === target) || ordered()[0];
  const label = (id) => {
    if (preview && preview.id === id) return 'Light test · ' + levels[preview.level];
    const row = get(id);
    return row.state === 'off' || row.state === 'unsupported' || !snapshot ? '' : 'Threats · ' + title(row);
  };
  function chip(host, child = false) {
    if (!host?.id || !snapshot) return '';
    const row = get(host.id);
    if (row.state === 'unsupported' && host.source !== 'paired') return '';
    return `<button type="button" class="guard-chip" data-guard-host="${escape(host.id)}" data-risk="${row.level}">${shield} ${child ? 'Host threats' : 'Threats'} <b>${escape(title(row))}</b><span>›</span></button>`;
  }
  function clearTest() {
    clearTimeout(previewTimer);
    preview = null;
  }
  function testLights(level) {
    clearTest();
    if (
      active() === 'threats' &&
      snapshot?.allowed &&
      get(target).state === 'off' &&
      ['watch', 'high', 'critical'].includes(level)
    ) {
      preview = { id: target, level };
      previewTimer = setTimeout(() => testLights(''), 20000);
    }
    update();
  }
  function update(force = false) {
    const colors = new Map();
    const current = ordered();
    if (
      preview &&
      (!lastOK ||
        !snapshot?.allowed ||
        active() !== 'threats' ||
        chosen()?.id !== preview.id ||
        get(preview.id).state !== 'off')
    )
      clearTest();
    // Expire at the sample deadline even if the next fetch stalls.
    clearTimeout(expiry);
    let deadline = review ? review.expires * 1000 : Infinity;
    const readings = current.map((h) => {
      const row = get(h.id);
      if (row.early_until) deadline = Math.min(deadline, row.early_until * 1000);
      if (row.state === 'live') deadline = Math.min(deadline, row.at * 1000 + 25001);
      return [h.id, row.state, row.level, defenseStatus(row)];
    });
    if (Number.isFinite(deadline)) expiry = setTimeout(() => update(), Math.max(1, deadline - Date.now()));
    const signature = JSON.stringify([readings, preview]);
    if (!force && previousSignals === signature) {
      if (active() === 'threats') render();
      return;
    }
    previousSignals = signature;
    const first = get(current[0]?.id);
    const alarms = current.filter((h) => hot(get(h.id)));
    const blind = current.some((h) =>
      ['stale', 'unavailable', 'unreadable', 'unconfirmed'].includes(get(h.id).state),
    );
    const status = alarms.length
      ? levels[first.level] + ' · ' + alarms.length + ' affected'
      : blind
        ? 'Check coverage'
        : current.some((h) => get(h.id).state === 'live')
          ? 'Live'
          : 'Monitor';
    button.dataset.risk = alarms.length
      ? first.level
      : blind
        ? 'lost'
        : status === 'Live'
          ? 'quiet'
          : 'unknown';
    button.dataset.tip = 'Threats · ' + status;
    button.setAttribute('aria-label', button.dataset.tip);
    button.setAttribute('aria-pressed', String(active() === 'threats'));
    for (const host of current) {
      const row = get(host.id);
      if (hot(row)) colors.set(host.id, { level: row.level, color: tones[row.level] });
    }
    if (preview) colors.set(preview.id, { level: preview.level, color: tones[preview.level], preview: true });
    paint(colors);
    if (active() === 'threats') render();
    else if (active()) {
      const slot = inspector.querySelector('.guard-slot');
      const host = hosts().find((h) => h.id === slot?.dataset.id);
      if (slot && host) {
        const chipButton = slot.querySelector('.guard-chip');
        const row = get(host.id);
        if (chipButton && snapshot && row.state !== 'unsupported') {
          chipButton.dataset.risk = row.level;
          chipButton.querySelector('b').textContent = title(row);
        } else slot.innerHTML = chip(host, active().startsWith('box:'));
      }
    }
  }
  function open(id) {
    if (busy) return;
    const testing = !!preview;
    selection = null;
    clearTest();
    result = defenseNote = '';
    review = null;
    target = id || ordered()[0]?.id || '';
    prompt = failure = '';
    cursor = 0;
    select('threats');
    if (testing) update();
    load(null, true);
  }
  function chart(row) {
    const end = Math.floor(((snapshot.at || 0) - 1) / 60) * 60;
    const step = range > 60 ? 3 : 1;
    const slots = range / step;
    const start = end - (range - 1) * 60;
    points = Array.from({ length: slots }, (_, i) => ({
      at: start + i * step * 60,
      amount: 0,
      observed: 0,
      seconds: step * 60,
      counts: Array(7).fill(0),
    }));
    for (const minute of row.history || []) {
      const p = points[Math.floor((minute[0] - start) / (60 * step))];
      if (!p) continue;
      p.observed += minute[8] * 5;
      for (let j = 0; j < 7; j++) {
        p.counts[j] += minute[1 + j];
        p.amount += minute[1 + j];
      }
    }
    const peak = Math.max(1, ...points.map((p) => p.amount));
    const width = 280 / slots;
    const bars = points
      .map((p, i) => {
        const h = p.amount ? Math.max(3, 46 * Math.sqrt(p.amount / peak)) : 2;
        const tint = p.counts[6]
          ? 'critical'
          : p.counts.some((v, j) => v >= snapshot.high[j] * step)
            ? 'high'
            : p.counts.some((v, j) => v >= snapshot.watch[j] * step)
              ? 'watch'
              : 'quiet';
        return `<rect x="${(width * i + 1).toFixed(2)}" y="${50 - h}" width="${(width - 2).toFixed(2)}" height="${h}" rx="1.5" fill="${p.observed ? tones[tint] : 'currentColor'}" opacity="${p.observed ? 1 : 0.18}"/>`;
      })
      .join('');
    const index = cursor ? points.findIndex((p) => p.at === cursor) : -1;
    return `<div class="guard-chart"><header><b>Event history</b><div>${[5, 30, 180].map((r) => `<button type="button" data-guard="range-${r}" aria-pressed="${range === r}">${r === 180 ? '3h' : r + 'm'}</button>`).join('')}</div></header>
    <div class="guard-plot"><svg aria-hidden="true" viewBox="0 0 280 52" preserveAspectRatio="none">${bars}</svg>
    <input type="range" min="0" max="${slots - 1}" value="${index < 0 ? slots - 1 : index}" aria-label="Inspect time in activity history" /></div>
    <div class="guard-axis"><span>${clock(start)}</span><span>${step === 1 ? '1 min' : '3 min'} bars</span><span>Now</span></div>
    <output class="guard-readout"></output></div>`;
  }
  function scrub() {
    const field = inspector.querySelector('.guard-plot input');
    const point = field && points[Number(field.value)];
    if (!point) return;
    const text =
      clock(point.at) + (point.observed && point.observed < point.seconds ? ' · Partial' : '') +
      ' · ' +
      (!point.observed
        ? 'No sample'
        : point.amount
          ? point.counts
              .map((v, i) => (v ? v + ' ' + names[i] : ''))
              .filter(Boolean)
              .join(' · ')
          : 'No matches');
    field.setAttribute('aria-valuetext', text);
    inspector.querySelector('.guard-readout').textContent = text;
    field.parentElement.style.setProperty('--pos', ((Number(field.value) + 0.5) / points.length) * 100 + '%');
  }
  function detail(host, row, plans, controls, defense) {
    if (!snapshot) return '<p>Checking the local monitor…</p>';
    if (!snapshot.allowed)
      return '<p>Monitoring is disabled by the operator. Check sync, threat settings and private storage.</p>';
    if (row.state === 'unsupported')
      return `<p>${host.source === 'paired' ? 'This device did not grant log access. Threat counts require explicit permission during pairing.' : 'Choose a registered Linux SSH server or a paired device with signal sharing enabled.'}</p>`;
    const howTo =
      host.id === 'coordinator'
        ? '<p>For restricted logs, open <b>Eden-Threats.command</b> on this Mac to review the optional private reader. Installation needs VPS administrator access.</p>'
        : '';
    if (row.state === 'off') {
      const test = `<section class="guard-test"><header><b>Test lights</b><span role="status">${preview ? 'Preview · ' + levels[preview.level] + ' · 20s' : 'Local preview'}</span></header>
        <div>${['watch', 'high', 'critical'].map((level) => `<button type="button" data-guard="test-${level}" data-risk="${level}" aria-pressed="${preview?.level === level}">${levels[level]}</button>`).join('')}</div>
        <p>${preview ? 'Simulated warning. The local view is paused.' : 'Try the three signals without reading any logs.'}</p>
        ${preview ? action('test-stop', 'End light test') : ''}</section>`;
      return `${controls}<section class="guard-intro">${shield}<h3>Monitor this island</h3><p>Count firewall, sign-in, ban and web events.</p>
    ${host.source === 'paired' ? '<p>Paired device · Anonymous counts allowed</p>' : ''}
    <p>Raw logs stay on the server. ${row.independent ? 'This view is paused. The VPS observer runs independently and keeps up to three hours of counts.' : 'Eden keeps anonymous counts for up to three hours while the Mac console runs.'}</p>
    ${preview ? '<button type="button" class="guard-primary" disabled>Start monitoring</button>' : action('enable', 'Start monitoring', true)}<small>Read-only · No blocking or firewall changes</small>${test}${plans}${howTo}</section>${defense}`;
    }
    const live = row.state === 'live';
    const watch = row.watch || snapshot.watch;
    const limitsForLevel = row.level === 'watch' ? watch : snapshot.high;
    const reason =
      row.level === 'critical'
        ? 6
        : live
          ? row.counts.reduce(
              (best, n, j) =>
                n >= limitsForLevel[j] &&
                (best < 0 || n / limitsForLevel[j] > row.counts[best] / limitsForLevel[best])
                  ? j
                  : best,
              -1,
            )
          : -1;
    const notices = {
      waiting: 'Waiting for the first reading from this server.',
      unavailable: 'The monitor could not get a verified reading. Check SSH or the receiver connection.',
      stale: 'No fresh reading. Current activity is unknown.',
      unconfirmed:
        'The journal is readable, but no matching source has been observed recently. Current coverage is unknown.',
      unreadable:
        'No supported logs are readable by this account. Check log availability and permissions on the server.',
    };
    const limits = row.limited
      ? 'Partial reading. Some records were skipped or exceeded the read limit.'
      : '';
    const summary = live
      ? hot(row)
        ? advice[reason]
        : 'No threshold crossed in the readable sources. Missing log entries can hide activity.'
      : notices[row.state];
    return `<section class="guard-summary" data-risk="${row.level}"><div><strong>${escape(title(row))}</strong><small>${live ? 'Live · ' : ''}${row.at ? clock(row.at, true) : 'Pending'}</small></div>
      ${live && hot(row) ? `<b>${names[reason]} · ${row.counts[reason]} in 60s</b>` : ''}<p>${escape(summary)}</p>${limits ? `<small>${limits}</small>` : ''}
      ${hot(row) ? '<p class="guard-scope">Host activity only. Workload health is separate.</p>' : ''}</section>
      ${row.state === 'unreadable' ? howTo : ''}
      <small class="coverage-line">Sources · ${row.coverage.filter(c => c >= 2).length} of ${sources.length} confirmed</small>
      ${defenseStatus(row) || review ? defense + controls : ''}
      ${
        live
          ? `<div class="guard-counts"><header><b>Last 60 seconds</b><small>Events</small></header>${names
              .map((name, i) => {
                const value = row.counts[i];
                if (!value && i === 6) return '';
                const measured = row.coverage[family[i]] >= 2 || value;
                return `<div class="guard-line" data-risk="${value >= snapshot.high[i] ? 'high' : value >= watch[i] ? 'watch' : 'unknown'}"><span>${name}</span><i><em style="width:${Math.min(100, (100 * value) / snapshot.high[i])}%"></em></i><b>${measured ? value : '—'}</b></div>`;
              })
              .join('')}</div>`
          : ''
      }
      ${row.history?.length ? chart(row) : '<div class="guard-empty-history"><small>History unavailable</small></div>'}
      <details class="guard-sources"><summary>Coverage &amp; thresholds</summary>
      ${sources.map((s, i) => `<div><span>${s}</span><b>${coverage[row.coverage[i]]}</b></div>`).join('')}
      <p>Journal access alone cannot confirm that a service logs events. A dash means coverage is unknown.</p>
      <div><b>Per minute</b><b>Watch / High</b></div>
      ${names
        .slice(0, 6)
        .map((s, i) => `<div><span>${s}</span><b>${watch[i]} / ${snapshot.high[i]}</b></div>`)
        .join('')}
      <p>Critical means an accepted SSH login followed at least five failures from one origin within a minute. These are review thresholds. They cannot establish a breach.</p>
      <p>Only anonymous counts leave this log reader. History expires after three hours. ${row.independent ? 'Clearing or pausing this view keeps the private VPS observer running.' : 'Stopping clears the local history.'}</p></details>
      ${plans}
      ${defenseStatus(row) || review ? '' : defense + controls}
      ${prompt ? `<div class="guard-confirm" role="group" aria-label="Review monitoring change"><strong>${escape(host.hostname)}</strong><p>${row.independent ? 'Clear local history' + (prompt === 'clear' ? '' : ' and pause this view') + '? The VPS keeps monitoring.' : prompt === 'clear' ? 'Clear this island’s history and continue monitoring?' : 'Stop monitoring this island and clear its history?'}</p>${action('cancel', 'Cancel')}${action('yes', prompt === 'clear' ? 'Clear history' : row.independent ? 'Pause local view' : 'Stop monitoring', true)}</div>` : `<footer>${action('clear', 'Clear history')}${action('disable', row.independent ? 'Pause local view' : 'Stop monitoring')}</footer>`}`;
  }
  function render() {
    const host = chosen();
    if (target !== (host?.id || '')) {
      prompt = '';
      review = null;
      result = defenseNote = '';
      selection = null;
      target = host?.id || '';
    }
    // Skip chart generation and focus/scroll changes on repeated samples.
    const row = get(host?.id);
    const plan = host && snapshot ? propose(host, row, snapshot, preview) : { ideas: [] };
    const available = {
      apply: canReview(row, 'apply', review?.kind, review),
      arm: canReview(row, 'arm', review?.kind, review),
      hold: plan.hold,
      early: plan.early,
      normal: row.early_until,
      release: snapshot?.setup_hold,
    };
    if (review && (review.expires * 1000 <= Date.now() || !available[review.change])) {
      const notice = 'Review expired or conditions changed. Check the current options.';
      if (review.remote) defenseNote = notice;
      else result = notice;
      review = null;
    }
    const key = JSON.stringify([
      target,
      row,
      plan,
      review,
      result,
      defenseNote,
      selection,
      snapshot?.setup_hold,
      snapshot?.touch_id,
      hosts().map((h) => [h.id, h.hostname, h.source]),
      previousSignals,
      range,
      prompt,
      failure,
      snapshot?.allowed,
      snapshot?.watch,
      snapshot?.high,
      Math.floor((snapshot?.at - 1) / 60),
    ]);
    if (!busy && previousView === key && inspector.querySelector('.guard-locate')) return;
    previousView = busy ? '' : key;
    if (!row.history?.length) points = [];
    const position = inspector.scrollTop;
    const wasReview = inspector.querySelector('.defense-review,.guard-review,.guard-confirm');
    const open = inspector.querySelector('.guard-sources')?.open;
    const expanded = [...inspector.querySelectorAll('[data-step][open]')].map((n) => n.dataset.step);
    const focus = inspector.contains(document.activeElement) ? document.activeElement : null;
    const keep =
      (focus?.hasAttribute('data-recovery') && 'recovery') ||
      focus?.dataset.guard ||
      (focus?.dataset.section && 'link-' + focus.dataset.section) ||
      (focus?.matches('summary')
        ? focus.parentElement?.dataset.step
          ? 'step-' + focus.parentElement.dataset.step
          : 'summary'
        : focus?.matches('input')
          ? 'input'
          : focus?.hasAttribute('data-close')
            ? 'close'
            : '');
    const many = hosts().length > 1;
    const list = many
      ? `<div class="guard-hosts"><small>Switch to</small>${ordered().filter(h => h.id !== host.id)
          .map(
            (h) =>
              `<button type="button" data-guard="host-${escape(h.id)}" aria-pressed="${host.id === h.id}" data-risk="${get(h.id).level}">${escape(h.hostname)} <b>${escape(title(get(h.id)))}</b></button>`,
          )
          .join('')}</div>`
      : '';
    const plans = recommendations(plan, preview, row.limited);
    const controls = preview || review?.remote ? '' : controlPanel(host, row, snapshot, plan, review, result);
    const defense =
      preview || (review && !review.remote) ? '' : mitigationPanel(host, row, review, defenseNote, selection);
    const identity = snapshot?.touch_id === 'paired' ? 'Touch ID paired' : snapshot?.touch_id === 'enrollment-required' ? 'Approvals locked · Open Eden-Touch-ID.command to pair' : '';
    const links = [['Overview', '.guard-summary'], ['History', '.guard-chart, .guard-empty-history']];
    if (defense || controls || plans)
      links.push(['Response', review || defenseStatus(row) ? '.guard-controls' : '.guard-plans, .guard-controls']);
    const pinned = host ? escape(host.hostname) + ' · ' + (preview ? 'Preview' : escape(title(row))) : 'No island';
    const body = `<div class="inspect-title"><div><small>${pinned}</small><h2>Threats</h2></div>
      ${host ? `<button type="button" class="guard-locate" aria-label="View island" data-focus="host:${escape(host.id)}">↗</button>` : ''}<button type="button" aria-label="Close inspector" data-close>×</button>
      ${host && snapshot?.allowed && !['unsupported','off'].includes(row.state) && row.coverage ? sections(links) : ''}</div>
      ${identity ? `<p class="guard-scope">${row.independent ? 'VPS observer · ' : ''}${identity}</p>` : ''}
      ${list}${host ? `${row.state === 'unsupported' ? controls : ''}${detail(host, row, plans, controls, defense)}` : controls + '<p>Connect a server to start monitoring.</p>'}
      ${failure ? `<p role="alert">${escape(failure)}</p>` : ''}`;
    inspector.innerHTML = body;
    const sources = inspector.querySelector('.guard-sources');
    if (sources && open) sources.open = true;
    for (const step of inspector.querySelectorAll('[data-step]'))
      if (expanded.includes(step.dataset.step)) step.open = true;
    scrub();
    if (busy) inspector.querySelectorAll('[data-guard]').forEach((n) => (n.disabled = true));
    if (keep) {
      const next = keep.startsWith('link-')
        ? [...inspector.querySelectorAll('[data-section]')].find(el => el.dataset.section === keep.slice(5))
        : keep.startsWith('step-')
        ? inspector.querySelector('[data-step="' + keep.slice(5) + '"] summary')
        : keep === 'summary'
          ? inspector.querySelector('.guard-sources summary')
          : keep === 'recovery'
            ? inspector.querySelector('[data-recovery]')
            : keep === 'input'
              ? inspector.querySelector(keep)
              : keep === 'close'
                ? inspector.querySelector('[data-close]')
                : [...inspector.querySelectorAll('[data-guard]')].find((n) => n.dataset.guard === keep);
      next?.focus({ preventScroll: true });
    }
    inspector.scrollTop = position;
    const decision = inspector.querySelector('.defense-review,.guard-review,.guard-confirm');
    const header = inspector.querySelector('.inspect-title');
    if (header) inspector.style.setProperty('--pin', header.offsetHeight + 'px');
    if (!wasReview && decision) {
      decision.scrollIntoView({ block: 'nearest' });
      decision.querySelector('button[data-guard$="cancel"]')?.focus({ preventScroll: true });
    }
  }
  function schedule() {
    clearTimeout(nextPoll);
    if (document.hidden) return;
    const idle =
      active() !== 'threats' && snapshot && Object.values(snapshot.hosts).every((h) => h.state === 'off');
    nextPoll = setTimeout(load, idle ? 15000 : 2500);
  }
  function dropHistory() {
    for (const [id, row] of Object.entries(snapshot?.hosts || {}))
      if (active() !== 'threats' || id !== target) delete row.history;
  }
  async function load(payload, force = false, remote = false) {
    if (busy || document.hidden || (pending && !payload && !force)) return;
    clearTimeout(nextPoll);
    pending?.abort();
    if (payload) busy = true;
    const request = (pending = new AbortController());
    const timeout = setTimeout(() => request.abort(), ['confirm','disable','clear'].includes(payload?.action) ? 55000 : 7000);
    const seq = ++version;
    const responseAction = remote || ['review', 'confirm'].includes(payload?.action);
    try {
      const history = active() === 'threats' ? target : '';
      if (responseAction) {
        const ack = await (remote ? window.edenApi.mitigation : window.edenApi.response)(
          payload,
          request.signal,
        );
        if (seq !== version || document.hidden || active() !== 'threats' || target !== history) return;
        if (
          payload.action === 'review' &&
          ack.state === 'review' &&
          ack.host === payload.host &&
          ack.change === payload.change &&
          (!remote || (ack.kind === payload.kind && ack.revision === payload.revision))
        ) {
          review = { ...ack, remote, recovery: false };
          return;
        }
        if (ack.state !== (remote ? 'queued' : 'applied')) throw new Error('Review the current options.');
        if (!remote) result = 'Change confirmed at ' + clock(Date.now() / 1000, true) + '.';
      }
      const data = await window.edenApi.threats(responseAction ? null : payload, history, request.signal);
      if (seq !== version) return;
      if (!validSnapshot(data)) throw new Error('Invalid monitoring response.');
      snapshot = document.hidden ? null : data;
      dropHistory();
      lastOK = Date.now();
      failure = '';
    } catch (error) {
      if (seq !== version) return;
      if (error.approvalDenied) {
        review = null;
        if (remote) defenseNote = error.message;
        else result = failure = error.message;
        return;
      }
      if (responseAction) {
        review = null;
        const message =
          request.signal.aborted || payload.action === 'confirm' || payload.action === 'stop'
            ? 'Could not confirm the outcome. Check current controls before retrying.'
            : error.message;
        if (remote) defenseNote = message;
        else result = message;
        return;
      }
      lastOK = 0;
      clearTest();
      points = [];
      for (const row of Object.values(snapshot?.hosts || {})) {
        delete row.history;
        if (row.state === 'live') Object.assign(row, { state: 'stale', level: 'unknown', counts: null });
      }
      failure = request.signal.aborted
        ? 'Monitor timed out. Retrying…'
        : error.message || 'Cannot reach the console.';
    } finally {
      clearTimeout(timeout);
      if (seq === version) {
        pending = null;
        busy = false;
        schedule();
        update();
      }
    }
  }
  inspector.addEventListener('input', (ev) => {
    if (!busy && !preview && ev.target.matches('select[data-guard="mitigate-select"]')) {
      selection = { kind: ev.target.value, revision: get(target).defense?.revision };
      defenseNote = '';
      render();
      return;
    }
    if (review?.remote && ev.target.matches('[data-recovery]')) {
      review.recovery = ev.target.checked;
      inspector.querySelector('[data-guard="mitigate-confirm"]').disabled = !review.recovery;
      return;
    }
    if (!ev.target.matches('.guard-plot input')) return;
    cursor = points[Number(ev.target.value)]?.at || 0;
    scrub();
  });
  inspector.addEventListener('click', (ev) => {
    const item = ev.target.closest('button');
    if (item?.dataset.guardHost) return open(item.dataset.guardHost);
    const id = item?.dataset.guard;
    if (!id || busy) return;
    if (id.startsWith('host-')) return open(id.slice(5));
    if (id.startsWith('test-')) return testLights(id.slice(5));
    if (preview) return;
    if (id.endsWith('-confirm') && review && review.expires * 1000 <= Date.now()) return render();
    if (id.startsWith('mitigate-') && !preview) {
      const change = id.slice(9);
      const decision = review;
      const revision = get(target).defense?.revision;
      review = null;
      result = prompt = defenseNote = '';
      if (
        change === 'confirm' &&
        decision?.remote &&
        decision.recovery &&
        decision.host === target &&
        decision.revision === revision &&
        canReview(get(target), decision.change, decision.kind, decision)
      ) {
        load({ action: 'confirm', ticket: decision.ticket, recovery: true }, false, true);
      } else if (['arm', 'apply'].includes(change)) {
        const kind = item.dataset.kind;
        if (canReview(get(target), change, kind))
          load({ action: 'review', host: target, change, revision, kind }, false, true);
      } else if (change === 'check') {
        selection = null;
        load({ action: change, host: target }, false, true);
      } else if (change === 'stop') load({ action: change, host: target, revision }, false, true);
      render();
      return;
    }
    if (id.startsWith('respond-') && !preview) {
      const change = id.slice(8),
        ticket = !review?.remote && review?.ticket;
      review = null;
      result = prompt = '';
      if (change === 'confirm' && ticket) load({ action: 'confirm', ticket });
      else if (['hold', 'release', 'early', 'normal'].includes(change))
        load({ action: 'review', host: change === 'release' ? '' : target, change });
      render();
      return;
    }
    if (id.startsWith('range-')) {
      range = Number(id.slice(6));
      cursor = 0;
    }
    if (id === 'clear' || id === 'disable') {
      review = null;
      result = defenseNote = '';
      prompt = id;
    }
    if (id === 'cancel') prompt = '';
    if (id === 'enable' || (id === 'yes' && prompt)) {
      const op = id === 'yes' ? prompt : id;
      if (chosen()?.id !== target) return render();
      prompt = '';
      cursor = 0;
      load({ host: chosen().id, action: op });
    }
    render();
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) load(null, true);
    else {
      clearTimeout(nextPoll);
      review = null;
      prompt = '';
      result = '';
      clearTest();
      if (!busy) {
        ++version;
        pending?.abort();
        pending = null;
      }
      points = [];
      snapshot = null;
      update();
    }
  });
  load();
  function close() {
    if (preview) {
      clearTest();
      update();
    }
    target = '';
    review = null;
    result = '';
    dropHistory();
    points = [];
    previousView = '';
    cursor = 0;
    inspector.replaceChildren();
  }
  return { open, update, render, label, chip, close, defense, selected: () => chosen()?.id };
}
