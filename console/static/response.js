// Local decision rules. Inventory only tailors text. It never grants authority.
const vendors = {
  coordinator: 'Coordinator',
  hostinger: 'Hostinger',
  hetzner: 'Hetzner',
  digitalocean: 'DigitalOcean',
  vultr: 'Vultr',
  hardware: 'Home server',
};
const sources = [0, 1, 2, 0, 3, 3, 0];
const escape = (text) => window.Eden.escape(String(text));
const fresh = (at, now, limit) => Number.isSafeInteger(at) && at > 0 && at <= now + 5 && now - at <= limit;
const labels = [
  'SSH failures',
  'Firewall blocks',
  'Fail2ban bans',
  'Sudo denials',
  'Web denials',
  'Web limits',
  'SSH acceptance',
];

export function contextFor(host, now = Date.now() / 1000) {
  const vendor = host.id === 'coordinator' ? 'coordinator' : host.vendor;
  const provider = Object.hasOwn(vendors, vendor) ? vendors[vendor] : '';
  const usable =
    host.source !== 'offline' && fresh(host.at, now, 900) && !['stale', 'unavailable'].includes(host.health);
  const stack = usable && fresh(host.fleet?.at, now, 900) ? host.fleet.containers || [] : [];
  const docker =
    stack.some((r) => r.engine === 'docker') ||
    (vendor === 'coordinator' && host.id === 'coordinator' && stack.length > 0);
  const podman = stack.some((r) => r.engine === 'podman');
  const system = usable ? host.system?.distribution || host.system_name || '' : '';
  const linux =
    usable &&
    (host.system?.family === 'Linux' ||
      (!host.system?.family && /^(linux|ubuntu|debian|raspbian|alpine|fedora|centos|rocky)$/i.test(system)));
  const home = vendor === 'hardware' || /^(raspbian|raspberry pi os)$/i.test(system);
  const hints = stack.map((r) => [r.service, r.label].join(' ')).join(' ');
  const proxy = ['NGINX', 'Caddy', 'Traefik', 'HAProxy', 'Apache'].find((name) =>
    new RegExp('(^|[^a-z0-9])' + name + '([^a-z0-9]|$)', 'i').test(hints),
  );
  const edge = home
    ? 'the router and host firewall'
    : provider
      ? 'the ' + provider + ' network policy and host firewall'
      : 'the upstream and host firewalls';
  const recovery = home
    ? 'Confirm local console access to the device first.'
    : provider
      ? 'Verify independent recovery access through ' + provider + ' first.'
      : 'Verify an independent recovery route first.';
  const path = docker
    ? 'Check Docker port publishing and forwarding as well as host input rules.'
    : podman
      ? 'Check Podman port publishing and the owning network namespace.'
      : 'Identify the service owning the destination before changing a rule.';
  const gateway = proxy
    ? 'A service label suggests ' + proxy + '. Confirm that it handles this route.'
    : 'Find the rejecting application or proxy in the server logs.';
  return {
    linux,
    docker,
    home,
    edge,
    recovery,
    path,
    gateway,
    proxy,
    label: [
      provider || (host.source === 'paired' ? 'Paired device' : 'Server'),
      system,
      docker && 'Docker',
      podman && 'Podman',
      !usable && 'Inventory out of date',
      usable && host.fleet?.complete === false && 'Partial inventory',
    ]
      .filter(Boolean)
      .join(' · '),
  };
}

function advice(index, c, cooldown) {
  switch (index) {
    case 6:
      return [
        'Verify the accepted login',
        c.recovery + ' Check the sign-in time and identity with the owner through a trusted channel.',
        'If unrecognized, preserve the original records and use a trusted console to restrict the affected account. Follow your incident procedure before further changes.',
        'Confirm expected administrators retain access. Review subsequent sign-ins and privileged activity.',
        'Restore access only after the account owner and incident lead validate recovery.',
      ];
    case 3:
      return [
        'Check privileged activity',
        'Match the denials to approved maintenance. Identify the local job or account involved.',
        'Pause a confirmed misconfigured job and correct its specific permission or invocation. Avoid blanket administrator grants.',
        'Have the owner verify one expected run and recheck denials.',
        'Restore the previous job definition if the correction fails.',
      ];
    case 0:
      return [
        cooldown ? 'Review the SSH ban duration' : 'Limit repeated SSH failures',
        c.recovery +
          ' Rule out a broken client and check whether retries share a network with administrators.',
        cooldown
          ? 'Confirm that the sshd jail is active and handles the failures. For persistent abuse, review a temporary increase in its base ban duration.'
          : 'Fix known clients first. For sustained unwanted traffic, review management access restrictions at ' +
            c.edge +
            '. Preserve the current access route.',
        'Keep the original session open, verify a second authorized login and watch the next full minute.',
        'Restore the previous access policy through the recovery console if valid users are affected.',
      ];
    case 1:
      return [
        'Check which traffic was dropped',
        'Blocked packets alone do not prove an outage. Compare service availability with ' + c.edge + '.',
        c.path +
          ' Keep effective denies in place. If availability is affected, review a narrow upstream rule with the network owner.',
        'Confirm legitimate clients can still reach the service and administration path.',
        'Revert only the new rule if it blocks expected traffic.',
      ];
    case 2:
      return [
        'Check the responsible jail',
        'Verify the jail name and match its ban times to the original service logs. Ban counts can cover several services.',
        'Keep working protection in place. Correct noisy clients or an overly broad filter after reviewing false positives.',
        'Verify expected access and follow new bans for a full minute.',
        'Revert the filter edit if valid clients are affected. Avoid a blanket unban.',
      ];
    case 4:
      return [
        'Trace rejected web requests',
        c.gateway + ' Compare the affected route with recent access policy or client changes.',
        'Correct a known client first. If abuse persists, test a route-specific limit while preserving legitimate traffic.',
        'Check expected sign-ins, error rates and latency after one change.',
        'Restore the previous route policy if valid requests fail.',
      ];
    case 5:
      return [
        'Reduce web retry pressure',
        c.gateway + ' Check whether expected clients are retrying too quickly.',
        'Have clients honor Retry-After when present and back off retries. ' +
          (c.proxy === 'NGINX'
            ? 'On a compatible NGINX staging route, measure a proposed limit with limit_req_dry_run before enforcement.'
            : 'Review the affected route’s rate budget against normal demand before adjusting it.'),
        'Compare successful requests, latency and 429s during a normal traffic window.',
        'Return to the previous client or route settings if availability falls.',
      ];
  }
}

// A preview illustrates a single scenario. It never enters the monitor or
// supplies evidence to an operator action.
export function propose(host, row, policy, preview = null, now = Date.now() / 1000) {
  const c = contextFor(host, now),
    watch = row.watch || policy.watch;
  const live = !preview && policy.allowed && row.state === 'live' && fresh(row.at, now, 25);
  const sample = { watch: 5, high: 0, critical: 6 }[preview?.level];
  const ideas = [];
  if (!live && sample === undefined) return { context: c.label, ideas, hold: false, early: false };
  for (let i = 0; i < 7; i++) {
    if (preview ? i !== sample : row.coverage[sources[i]] < 2 || row.counts[i] < watch[i]) continue;
    if (i === 0 && live && row.counts[6]) continue;
    const severity =
      preview?.level || (i === 6 ? 'critical' : row.counts[i] >= policy.high[i] ? 'high' : 'watch');
    const cooldown =
      live &&
      i === 0 &&
      severity === 'high' &&
      c.linux &&
      host.health === 'healthy' &&
      host.fleet?.complete !== false &&
      row.coverage[2] >= 2 &&
      row.counts[2] > 0 &&
      !row.limited &&
      row.counts[3] < policy.high[3];
    const [title, check, adjust, verify, undo] = advice(i, c, cooldown);
    ideas.push({
      id: i,
      title,
      check,
      adjust,
      verify,
      undo,
      cooldown,
      severity,
      reason: preview ? 'Illustration only' : labels[i] + ' · ' + row.counts[i] + ' in 60s',
      priority: i === 6 ? 4 : severity === 'high' ? (i === 3 ? 3 : 2) : 1,
      ratio: preview ? 1 : row.counts[i] / policy.high[i],
    });
  }
  ideas.sort((a, b) => b.priority - a.priority || b.ratio - a.ratio || a.id - b.id);
  const reliable = live && !row.limited;
  return {
    context: c.label,
    ideas,
    early: reliable && !row.early_until,
    hold:
      reliable &&
      !policy.setup_hold &&
      [0, 3, 6].some((i) => row.coverage[0] >= 2 && row.counts[i] >= policy.high[i]),
  };
}

export function recommendations(plan, preview, limited) {
  if (!plan.ideas.length) return '';
  const steps = plan.ideas
    .map(
      (idea) => `<details data-step="${idea.id}" data-risk="${idea.severity}">
    <summary><span>${escape(idea.title)}<small>${escape(idea.reason)}</small></span></summary>
    <p><b>Check</b> ${escape(idea.check)}</p>
    ${
      limited
        ? '<p>Reading incomplete. Verify the source locally before considering a change.</p>'
        : `<p><b>Adjustment</b> ${escape(idea.adjust)}</p>
      ${idea.cooldown ? '<p class="guard-handoff"><b>Administrator review</b> Check safeguards under Island response. Shared clients can be locked out. <a href="/api/response/guide" target="_blank" rel="noopener noreferrer">Read the recovery guide ↗</a></p>' : ''}
      <p><b>Verify</b> ${escape(idea.verify)}</p>
      <p><b>Recovery</b> ${escape(idea.undo)}</p>`
    }
    </details>`,
    )
    .join('');
  return `<section class="guard-plans">
    <header><b>${preview ? 'Example response' : 'Suggested response'}</b><small>${preview ? 'Simulation' : 'Manual review'}</small></header>
    <small>${escape(plan.context)}</small>${steps}</section>`;
}

const changes = {
  early: 'Raise sensitivity',
  normal: 'Restore sensitivity',
  hold: 'Pause new server setup',
  release: 'Resume server setup',
};
const button = (change, title = changes[change]) =>
  `<button type="button" data-guard="respond-${change}">${escape(title)}</button>`;
const time = (ts) =>
  new Date(ts * 1000).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' });

export function controlPanel(host, row, policy, plan, review, note) {
  if (!policy) return '';
  const options = [];
  if (policy.setup_hold)
    options.push(
      `<p>New server setup paused across Eden until ${time(policy.setup_hold)}.</p>${button('release', 'Review release')}`,
    );
  if (row.early_until)
    options.push(`<p>Earlier warnings on this island until ${time(row.early_until)}.</p>${button('normal')}`);
  if (plan.hold) options.push(button('hold'));
  if (plan.early) options.push(button('early'));
  if (!options.length && !note && !review) return '';
  let body = options.join('');
  if (review) {
    const scope = ['early', 'normal'].includes(review.change);
    const change = scope
      ? `Watch per minute · SSH ${review.watch[0]}, firewall ${review.watch[1]}, bans ${review.watch[2]}, sudo ${review.watch[3]}, web denials ${review.watch[4]}, web limits ${review.watch[5]}. High and Critical stay unchanged.${review.change === 'early' ? ' More warnings are possible. Ends after 15 min or restore early.' : ''}`
      : review.change === 'hold'
        ? 'Pause new invitations, SSH additions and hosted setup across all console sessions for 15 minutes. Existing invitations, running tasks and access to servers continue. You can release early.'
        : 'Allow new server setup in all console sessions again. Previous reviews remain invalid.';
    body = `<div class="guard-review"><strong>${escape(changes[review.change])}</strong>
      <small>${escape(scope ? host.hostname : 'All console sessions')} · Review by ${time(review.expires)}</small>
      <p>${escape(change)}</p>${button('cancel', 'Cancel')}${button('confirm', changes[review.change])}</div>`;
  }
  return `<section class="guard-controls"><header><b>Eden controls</b><small>Local only</small></header>
    ${note ? `<p role="status">${escape(note)}</p>` : ''}${body}
    ${!review && (plan.hold || plan.early) ? '<small>Review scope and duration before applying.</small>' : ''}</section>`;
}
