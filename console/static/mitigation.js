// The operator only sends a category. The server decides the exact enrolled target.
const escape = (text) => window.Eden.escape(String(text));
const time = (at) => new Date(at * 1000).toLocaleTimeString('en-GB', { hour12: false });
const kinds = {
  ssh: ['SSH failures', 'SSH'],
  firewall: ['Firewall drops', 'Firewall'],
  bans: ['Fail2ban surges', 'Bans'],
  sudo: ['Sudo denials', 'Sudo'],
  web: ['Web 401 / 403', 'Web'],
  rate: ['HTTP 429', 'Rate limit'],
  login: ['SSH login after failures', 'Login'],
};
const order = Object.keys(kinds);
const job = (key) => key === 'login' || key === 'sudo';
const button = (action, label, disabled = false, kind = '') =>
  `<button type="button" data-guard="mitigate-${action}" data-kind="${escape(kind)}" ${disabled ? 'disabled' : ''}>${escape(label)}</button>`;

const labels = {
  idle: 'Off',
  checking: 'Checking…',
  ready: 'Checked',
  armed: 'Auto armed',
  applying: 'Applying…',
  verifying: 'Verifying…',
  active: 'Verified',
  restoring: 'Rolling back…',
  restored: 'Restored',
  orphan: 'Recovery',
  stopped: 'Stopped',
  blocked: 'Check failed',
  drift: 'Policy changed',
  expired: 'Expired',
  unknown: 'Unconfirmed',
};

function status(d, now) {
  if (d.state === 'active' && (now > d.checked_at + 25 || now >= d.until)) return 'Check rollback';
  if (d.state === 'armed' && now >= d.until) return 'Check expiry';
  return labels[d.state];
}
export function defenseStatus(row, now = Date.now() / 1000) {
  const d = row.defense;
  if (
    !d ||
    !['armed', 'applying', 'verifying', 'active', 'restoring', 'unknown', 'drift', 'orphan'].includes(d.state)
  )
    return '';
  const key = d.state === 'armed' ? (d.chosen?.length > 1 ? 'any' : d.chosen?.[0]) : d.kind;
  return (kinds[key]?.[1] || 'Defense') + ' · ' + status(d, now);
}
function options(d) {
  return Object.values(d.plans || {}).filter((p) => p && Object.hasOwn(kinds, p.kind));
}
function selected(d, kind) {
  return options(d).filter((p) => (kind === 'any' ? p.can_arm : kind === p.kind));
}

export function canReview(row, change, kind, review) {
  const d = row.defense;
  if (!d || d.state !== 'ready' || row.state !== 'live' || row.limited || d.until * 1000 <= Date.now())
    return false;
  const plans = selected(d, kind);
  if (!plans.length || (kind === 'any' && change !== 'arm')) return false;
  if (
    review &&
    (review.revision !== d.revision ||
      !Array.isArray(review.approval) ||
      review.approval.length !== plans.length ||
      plans.some((p, i) =>
        ['kind', 'target', 'before', 'after'].some((field) => p[field] !== review.approval[i]?.[field]),
      ))
  )
    return false;
  return plans.every((p) => (change === 'apply' ? p.can_apply : change === 'arm' && p.can_arm));
}

const delta = (p) => (job(p.kind) ? 'Hold new starts' : `${p.before}s → ${p.after}s`);
const targetLine = (p) =>
  `<div class="defense-delta"><strong>${escape(delta(p))}</strong><small>${escape(p.target)}</small></div>`;
const list = (plans) =>
  `<ul class="defense-scope">${plans.map((p) => `<li><b>${kinds[p.kind][0]}</b>${targetLine(p)}</li>`).join('')}</ul>`;

function confirmPanel(host, review) {
  const auto = review.change === 'arm',
    plans = review.approval;
  const hasJob = plans.some((p) => job(p.kind)),
    hasJail = plans.some((p) => !job(p.kind));
  return `<div class="defense-review">
    <div class="review-heading"><strong>${escape(host.hostname)}</strong>
    <small>${escape(host.id)} · Review by ${time(review.expires)}</small></div>
    ${auto ? '<p>One response in the next hour, after three consecutive qualifying readings. First qualifying category wins in the order shown.</p>' : ''}
    ${list(plans)}
    ${hasJob ? '<p>Skip new runs of the listed job for up to 15 min. Running work and login sessions continue. Missed runs are not replayed.</p>' : ''}
    ${hasJail ? '<p>Increase the base duration for new bans for up to 15 min. Shared clients can be locked out. Existing bans can last longer.</p>' : ''}
    <small>SSH checks every 10s · Early rollback if verification fails.</small>
    <label><input type="checkbox" data-recovery ${review.recovery ? 'checked' : ''}> I tested independent recovery access to this server and kept a session open.</label>
    ${button('cancel', 'Cancel')}${button('confirm', auto ? 'Arm once · 1h' : 'Approve & apply', !review.recovery)}
  </div>`;
}

function readyPanel(row, d, choice) {
  const all = options(d),
    multi = all.filter((p) => p.can_arm).length > 1;
  const current =
    choice?.revision === d.revision &&
    (all.some((p) => p.kind === choice.kind) || (multi && choice.kind === 'any'))
      ? choice.kind
      : d.kind;
  const focus = selected(d, current);
  const selector =
    all.length > 1
      ? `<select data-guard="mitigate-select" aria-label="Response category">
    ${all.map((p) => `<option value="${p.kind}" ${p.kind === current ? 'selected' : ''}>${kinds[p.kind][0]}${p.can_apply ? ' · Ready' : ''}</option>`).join('')}
    ${multi ? `<option value="any" ${current === 'any' ? 'selected' : ''}>All eligible · One response</option>` : ''}
  </select>`
      : '';
  if (!focus.length) return selector + button('check', 'Refresh check');
  if (current === 'any')
    return (
      selector +
      `<p>First qualifying signal across ${focus.length} categories. One change at most.</p>` +
      list(focus) +
      button('check', 'Refresh check') +
      (canReview(row, 'arm', current) ? button('arm', 'Review automation', false, current) : '')
    );
  const p = focus[0];
  const apply = canReview(row, 'apply', current),
    arm = canReview(row, 'arm', current);
  const info =
    row.state !== 'live'
      ? 'Live monitoring required.'
      : row.limited || !p.coverage
        ? 'Check source coverage before acting.'
        : !p.safe
          ? 'Review higher-priority sign-in or sudo activity first.'
          : !job(current) && !p.bans
            ? 'No qualifying ban in this jail. Check again if activity continues.'
            : !apply
              ? 'Waiting for qualifying readings.'
              : job(current)
                ? 'The enrolled job is inactive. This hold skips future runs only.'
                : 'Protected management address and active jail bans confirmed.';
  return (
    selector +
    (selector ? '' : `<small>${kinds[p.kind][0]}</small>`) +
    targetLine(p) +
    `<p>${info}</p>${!p.auto ? '<small>Automation disabled on this server for this response.</small>' : ''}` +
    (apply ? button('apply', 'Review once', false, current) : '') +
    (arm ? button('arm', 'Review automation', false, current) : '') +
    button('check', 'Refresh check')
  );
}

function feedback(d, row, p) {
  if (!p || !d.applied_at || row.state !== 'live' || row.limited) return '';
  const index = order.indexOf(p.kind);
  const after = row.at >= d.applied_at + 60;
  return `<small>${kinds[p.kind][0]} per minute · ${escape(d.baseline)} before · ${escape(row.counts[index])} now<br>${after ? 'Counts alone cannot establish recovery.' : 'Waiting for a full minute after the change.'}</small>`;
}

export function mitigationPanel(host, row, review, note, choice) {
  const d = row.defense;
  if (!d || !Object.hasOwn(labels, d.state)) return '';
  const expired = d.state === 'ready' && d.until * 1000 <= Date.now();
  const state = expired ? 'expired' : d.state;
  const label = expired ? labels.expired : status(d, Date.now() / 1000);
  const mode = d.mode === 'auto' ? 'Automatic' : 'Manual';
  const p = options(d).find((p) => p.kind === d.kind);
  const hold = job(d.kind);
  const guide =
    '<a href="/api/response/guide" target="_blank" rel="noopener noreferrer">Setup & recovery ↗</a>';
  let content = '';
  if (review) content = confirmPanel(host, review);
  else if (state === 'ready') content = readyPanel(row, d, choice);
  else if (state === 'armed') {
    content = `<p>One response until ${time(d.until)} · Three qualifying readings required.</p>
      <ul class="defense-armed">${(d.chosen || [])
        .filter((k) => Object.hasOwn(kinds, k))
        .map((k) => `<li><span>${kinds[k][0]}</span><b>${escape(d.progress?.[k] || 0)}/3</b></li>`)
        .join('')}</ul>
      ${button('stop', 'Disarm')}`;
  } else {
    const messages = {
      idle: 'Choose eligible jails or jobs with Eden-Defense.command on your Mac. Automation starts off.',
      checking: 'Checking this island’s enrolled targets and recovery path…',
      applying: `${mode} · Rechecking access, evidence and recovery timers.`,
      verifying: 'Confirming the change and recovery timers through a new SSH connection.',
      active:
        label === 'Verified'
          ? `${mode} · SSH and ${hold ? 'job hold' : 'duration'} verified at ${time(d.checked_at)}. Rollback by ${time(d.until)}. Checks repeat every 10s.`
          : 'Verification overdue. Check the server through independent access.',
      restoring: 'Restoring the original state and reading it back.',
      restored: `${hold ? 'Temporary hold removed' : 'Confirmed ' + d.before + 's'} at ${time(d.checked_at)}. ${hold ? 'Skipped runs were not restarted.' : 'Existing bans may continue.'} Automation is off.`,
      stopped: 'Automation is off. Review the current readings and coverage before rearming.',
      blocked: 'Check enrollment, access, evidence and the approved target before trying again.',
      drift: 'Eden found an unexpected setting and left it in place. Check the server independently.',
      expired: 'Permission expired. Check safeguards again to start a new review.',
      unknown: 'Rollback unconfirmed. Verify the approved target through independent access now.',
      orphan: 'A previous change is still present. Let the server watchdog restore it or roll it back now.',
    };
    const show = ['active', 'verifying', 'orphan', 'applying', 'restoring'].includes(state);
    const danger = ['unknown', 'drift', 'orphan'].includes(state) || label === 'Check rollback';
    content = `${p && show ? '<small>' + kinds[p.kind][0] + '</small>' + targetLine(p) : ''}
      <p role="${danger ? 'alert' : 'status'}">${escape(d.stopping && show ? 'Stopping and checking for a pending change…' : messages[state])}</p>`;
    if (state === 'active') content += feedback(d, row, p);
    if (['applying', 'verifying', 'active', 'orphan'].includes(state))
      content += button('stop', 'Roll back now', d.stopping);
    if (['idle', 'unknown', 'restored', 'expired', 'stopped', 'blocked', 'drift'].includes(state))
      content += button('check', state === 'unknown' ? 'Check rollback' : 'Check safeguards');
  }
  const missing = (d.unavailable || []).filter((k) => Object.hasOwn(kinds, k)).map((k) => kinds[k][0]);
  return `<section class="guard-controls guard-defense" data-phase="${state}">
    <header><b>Island response</b><small>${review ? 'Review' : label}</small></header>
    ${!review && ['applying','verifying','active','restoring','unknown','orphan'].includes(state)
      ? `<small>Deadline · ${d.until ? time(d.until) : 'Unknown'} · Last check · ${d.checked_at ? time(d.checked_at) : 'Unknown'}</small>` : ''}
    ${note ? `<p role="alert">${escape(note)}</p>` : ''}${content}
    ${!review && missing.length ? `<small>Check setup · ${missing.join(', ')}</small>` : ''}
    <footer><small>${escape(host.id)}</small>${guide}</footer>
  </section>`;
}
