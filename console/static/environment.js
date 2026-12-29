// The world persists while focused tools open above it. Only named local actions are exposed.
import { topology, connections, boxKey } from './topology.js';
import { setupServers } from './setup.js';
import { createThreats } from './threats.js';
import { createAtlas } from './atlas.js';
let loadingWorld, requestedView;

const $ = (s) => document.querySelector(s),
  root = $('#environment'),
  inspector = $('#inspector'),
  tip = $('#world-tooltip'),
  dock = $('#world-dock'),
  labels = $('#station-labels');
const names = {};
let map,
  threats,
  network,
  report,
  checking = false;
const icons = {
  network: 'M4 5h6v6H4zM15 13h6v6h-6zM10 8h8v5M7 11v5h8',
  pause: 'M8 5v14M16 5v14',
  play: 'M7 4v16l13-8z',
  plus: 'M5 12h14M12 5v14',
  minus: 'M5 12h14',
  focus: 'M3 9V4h5m8 0h5v5m0 6v5h-5m-8 0H3v-5M9 12a3 3 0 1 1 6 0 3 3 0 1 1-6 0',
  orbit: 'M4 13c-5-7 19-9 17-2-.5 4-10 5-15 3m2-3-4 3 3 4M12 3v18',
  layers: 'M2 8l10-5 10 5-10 5zM2 12l10 5 10-5M2 16l10 5 10-5',
  close: 'M6 6l12 12M6 18 18 6',
  bell: 'M4 17h16l-2-3V9a6 6 0 1 0-12 0v5zM10 20a3 3 0 0 0 4 0',
  cube: 'M12 2 2.8 7.4v10L12 22l9.2-4.6v-10zM3 7l9 5 9-5M12 12v10',
  chevron: 'M9 5l7 7-7 7',
  home: 'M3 10l9-7 9 7v11h-7v-7h-4v7H3z',
};
const icon = (id) =>
  icons[id]
    ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="' +
      icons[id] +
      '"/></svg>'
    : window.Eden.icon(id);
const e = (v) => window.Eden.escape(v);
const time = (ts) =>
  Number.isFinite(ts) && ts > 0
    ? new Date(ts * 1000).toLocaleString('en-GB', {
        day: 'numeric',
        month: 'short',
        hour: '2-digit',
        minute: '2-digit',
      })
    : 'Unavailable';
const amount = (v) =>
  !Number.isFinite(v)
    ? 'Unmeasured'
    : v >= 2 ** 30
      ? (v / 2 ** 30).toFixed(1) + ' GiB'
      : v >= 2 ** 20
        ? (v / 2 ** 20).toFixed(1) + ' MiB'
        : Math.round(v / 1024) + ' KiB';
const cpu = (v) => (Number.isFinite(v) ? v.toFixed(2) + '%' : 'Unmeasured');
function uptime(t) {
  return !Number.isFinite(t)
    ? 'Unknown'
    : t >= 86400
      ? Math.floor(t / 86400) + 'd ' + Math.floor((t % 86400) / 3600) + 'h'
      : t >= 3600
        ? Math.floor(t / 3600) + 'h ' + Math.floor((t % 3600) / 60) + 'm'
        : Math.floor(t / 60) + 'm';
}
let world,
  atlas,
  data,
  active = '',
  over = '',
  keyed = false,
  inspectorOpener = null,
  started = false,
  visible = true;
const stationButtons = {};
function info(id) {
  const station = map.station(id);
  const h =
      (id === 'eden'
        ? map.hosts.find((host) => host.coordinator || host.id === 'coordinator')
        : station?.host) ||
      data.host ||
      {},
    latest = h.samples?.at(-1) || {},
    fleet = h.fleet?.containers || [];
  const summary = map.workloads.get(id)?.row;
  const row = (extraInfo?.id === id && extraInfo.revision === h.revision && extraInfo.row) || summary;
  const projects = Object.values(data.catalog?.projects || {}),
    fresh = !window.Eden.isStale(h);
  const trial = data.evidence || {},
    control = data.control || {},
    worker = data.desktop_worker;
  const portable = h.id !== 'coordinator' && !h.coordinator;
  const status =
    h.health === 'unavailable' ? 'Unavailable' : fresh ? h.health || 'Unknown' : h.at ? 'Stale' : 'Offline';
  const base = (name, kind, state, items, note, links) => ({ name, kind, state, items, note, links });
  const health = (v) => (fresh && !['unavailable', 'stale'].includes(status) ? v || 'Unknown' : status);
  if (row)
    return base(
      row.label,
      (h.hostname || 'Servers') + '  /  ' + (row.engine || row.service || 'Container'),
      health(row.health),
      [
        ...(row.kind === 'service'
          ? [
              ['State', row.status || 'Unknown'],
              ['Source', 'System services'],
            ]
          : []),
        ['CPU', cpu(row.usage?.cpu_pct)],
        ['Memory', amount(row.usage?.memory_bytes)],
        ['Uptime', uptime(row.age_seconds)],
        ['Restarts', row.restarts ?? 'Unknown'],
        [
          'Memory limit',
          row.limits?.memory_bytes
            ? amount(row.limits.memory_bytes)
            : portable || !row.limits
              ? 'Unknown'
              : 'No fixed cap',
        ],
        ...(row.kind === 'service' ? [] : [['Source', row.engine || h.source || 'Container']]),
        ['Instance', row.instance ?? 'Unknown'],
        ['Measured', time(h.fleet.at)],
      ],
      row.kind === 'service'
        ? 'System service. Only the state reported by its service manager is available.'
        : 'Read-only container inspection. Changes follow the project’s own release process.',
      [[':' + station.id, 'View all workloads']],
    );
  if (id.startsWith('box:'))
    return base(
      'Workload unavailable',
      h.hostname || 'Servers',
      'Offline',
      [],
      'The current observation does not include this workload.',
      [[':' + station.id, 'View all workloads']],
    );
  if (id === 'projects')
    return base(
      names[id],
      'GitHub  /  Read-only',
      !projects.length ? 'Unavailable' : projects.some(p => !p.inventory_complete) ? 'Partial' : 'Inventory',
      [
        [
          'Repositories',
          projects.length
            ? projects.filter((p) => p.inventory_complete).length + ' of ' + projects.length
            : 'No inventory',
        ],
        ['Last inventory', time(data.catalog?.generated_at)],
        ['Protected branches', projects.filter((p) => p.branch_protected === true).length + ' confirmed'],
        ['Open issues sampled', projects.reduce((n, p) => n + (p.open_issues?.length || 0), 0)],
        [
          'Qualified tasks',
          data.reliability?.expires > Date.now() / 1000
            ? String(data.reliability.qualification?.eligible_tasks ?? 0) + ' / 10'
            : 'Review in Settings',
        ],
      ],
      !projects.length ? 'Check the catalog in Projects.' :
        projects.some(p => !p.inventory_complete) ? 'Partial inventory. Review incomplete repositories in Projects.' :
        'Read-only GitHub inventory.',
      [
        ['projects', 'Explore projects'],
        ['missions', 'Plan a mission'],
      ],
    );
  if (id === 'worker')
    return base(
      names[id],
      'Local operator',
      control.controls?.emergency_stop ? 'Paused' : 'Local',
      [
        ['Missions', control.mission_count ?? control.missions?.length ?? 'Open to inspect'],
        ['Desktop self-test', worker?.status || 'No report'],
        ['Cleanup', worker?.cleanup || 'No report'],
        ['External VM', 'Unqualified'],
        ['Auto-dispatch', 'Off'],
      ],
      control.controls?.emergency_stop ? 'Review recovery in Controls.' :
        worker?.status ? 'Review the next stage in Mission control.' : 'Check local qualification in Controls.',
      [
        ['missions', 'Open mission control'],
        ['settings', 'Permissions & limits'],
      ],
    );
  if (id === 'evidence')
    return base(
      names[id],
      'Local  /  Private',
      trial.integrity?.verified
        ? trial.fresh && (!trial.expires || trial.expires > Date.now() / 1000)
          ? 'Verified'
          : 'Expired'
        : data.evidence
          ? 'Unavailable'
          : 'Open to inspect',
      [
        [
          'Candidate',
          (
            trial.summary?.candidate ||
            trial.binding?.candidate ||
            trial.summary?.positive?.candidate ||
            ''
          ).slice?.(0, 10) || 'Unavailable',
        ],
        [
          'Pilot proof sets',
          data.reliability?.expires > Date.now() / 1000
            ? data.reliability.pilot?.valid_proof_trials
            : 'Review in Settings',
        ],
        ['Ledger events', trial.events?.length ?? 'Unavailable'],
        ['Published', trial.published == null ? 'Unknown' : trial.published ? 'Yes' : 'No'],
        ['Deployed', trial.deployed == null ? 'Unknown' : trial.deployed ? 'Yes' : 'No'],
      ],
      trial.integrity?.verified ? 'Publication and deployment are separate decisions.' : 'Check the trial in Evidence studio.',
      [['evidence', 'Inspect evidence']],
    );
  if (station?.kind === 'fleet')
    return base(
      h.hostname || 'Servers',
      [h.provider, h.system_name, h.system?.architecture, threats?.defense(h.id) || 'Read-only inventory']
        .filter(Boolean)
        .join('  /  '),
      status,
      [
        ['Workloads', h.fleet?.at ? fleet.length + ' observed' : 'Pending inventory'],
        ['Available RAM', amount(latest.mem_available)],
        ...(portable
          ? [
              ['Host CPU', cpu(latest.cpu_pct)],
              ['Uptime', uptime(h.system?.uptime_seconds)],
            ]
          : []),
        ['Available disk', amount(latest.disk_available)],
        ['Total RAM', amount(h.memory_total)],
        ['Host CPUs', h.cpu_count ?? '—'],
        ['Load · 1 minute', latest.load?.toFixed(2) ?? '—'],
        ['Measured', time(h.at)],
        ...(h.refresh_failed
          ? [
              ['Sample health', h.sample_health || h.health || 'Unknown'],
              ['Last attempt', time(h.last_refresh)],
              ['Last success', time(h.last_success || h.at)],
              ['Next retry', h.source === 'offline' ? 'Manual import' : time(data.sync?.next_retry)],
            ]
          : []),
      ],
      !h.id
        ? 'Use the server picker to connect a machine.'
        : h.fleet?.complete === false
          ? 'Partial inventory. Only the workloads reported by the host are shown.'
          : fleet.length
            ? ''
            : h.fleet?.at ? 'No workloads reported.' : 'Inventory unavailable.',
      [
        ['infrastructure', 'Host checks'],
        ['metrics', 'Capacity history'],
      ],
    );
  if (id === 'connections') {
    const observed = network.observed;
    const complete = Array.from(network.coverage.values()).filter((v) => v === 'observed').length;
    return base(
      'Connections',
      'Passive observation',
      !observed
        ? network.state === 'pending'
          ? 'Checking'
          : network.state
        : !network.coverage.size
          ? 'No sources'
          : complete === network.coverage.size
            ? 'Observed'
            : 'Partial',
      [
        [
          'TCP connections',
          observed && network.coverage.size
            ? network.pairs.reduce((n, p) => p.count + n, 0) + ' matched'
            : 'Unavailable',
        ],
        ['Shared networks', observed ? network.memberships.length : 'Unavailable'],
        ['Last sample', time(network.at)],
      ],
      'Blue arcs show TCP connections matched at both ends. Pick a workload to see shared networks in gold. Green paths lead to Eden’s observation tools.',
      [],
    );
  }
  if (id === 'issues')
    return base(
      'Signals',
      h.hostname || 'Selected server',
      fresh && h.health !== 'unavailable' && !h.refresh_failed && !data.readFailed ? 'Current' : 'Check sync',
      [
        ['Last sample', time(h.at)],
        ['Findings', Array.isArray(h.incidents) ? h.incidents.length : 'Unavailable'],
      ],
      portable
        ? 'Findings apply to this server’s last observation.'
        : 'These findings belong to individual projects. Host observation stays separate.',
      [['infrastructure', 'Inspect checks']],
    );
  if (portable)
    return base(
      'Eden Control',
      'Local  /  Observer',
      status,
      [
        ['Server', h.hostname || 'None selected'],
        ['Source', h.source || 'Unavailable'],
        ['Task admission', 'Disabled'],
        ['Publication', 'Disabled'],
        ['Measured', time(h.at)],
      ],
      'This view reads observations on the operator workstation. It grants no deployment access to the selected server.',
      [
        [':' + map.islands[0].id, 'Inspect server'],
        ['settings', 'Controls & limits'],
        ['metrics', 'Capacity history'],
      ],
    );
  return base(
    'Eden Control',
    h.hostname + '  /  Read-only Coordinator',
    status,
    [
      ['Task admission', 'Disabled'],
      ['Publication', 'Disabled'],
      ['Observed', uptime(h.canary?.elapsed)],
      ['CPU', cpu(latest.cpu_pct)],
      ['Memory', amount(latest.memory_bytes)],
      ['SQLite', amount(latest.state_bytes)],
      ['Canary', h.canary?.count ? h.canary.count + ' / 577 samples' : 'Unavailable'],
      ['Measured', time(h.at)],
    ],
    'Observation time does not grant approval.',
    [
      ['infrastructure', 'Inspect deployment'],
      ['settings', 'Controls & limits'],
      ['metrics', 'Resource history'],
    ],
  );
}
function badge(status) {
  const tone =
    /healthy|verified|current/i.test(status) && !/unhealthy/i.test(status)
      ? 'ok'
      : /offli|unavail|unhealth|stale|paused|expired|pending|sync/i.test(status)
        ? 'warn'
        : 'neutral';
  return '<span class="world-badge ' + tone + '">' + e(status) + '</span>';
}
function details(items) {
  return (
    '<dl>' + items.map(([a, b]) => '<div><dt>' + e(a) + '</dt><dd>' + e(b) + '</dd></div>').join('') + '</dl>'
  );
}
function button(id, title, glyph, action) {
  const b = document.createElement('button');
  b.type = 'button';
  b.setAttribute('aria-label', title);
  b.className = 'scene-action';
  b.dataset.tip = title;
  b.id = 'scene-' + id;
  b.innerHTML = icon(glyph);
  b.addEventListener('click', action);
  return b;
}
function hover(id, x = 0, y = 0) {
  if (
    root.dataset.transition === 'active' ||
    !$('#host-list').hidden ||
    $('#server-setup').open ||
    !map?.station(id)
  )
    id = '';
  if (!id || !data || active === id || document.body.classList.contains('tool-open')) {
    tip.hidden = true;
    over = '';
    return;
  }
  if (over !== id) {
    const item = info(id);
    const parent = map.workloads.get(id)?.island;
    const source = map.station(id)?.host;
    const peers = parent ? network?.peers(id) : map.nodes.get(id)?.host ? network?.serverPeers(id) : null;
    const count = peers ? [...peers.values()].reduce((a, b) => a + b, 0) : 0;
    over = id;
    tip.innerHTML =
      '<header><b>' +
      e(item.name) +
      '</b>' +
      badge(item.state) +
      '</header>' +
      details(item.items.slice(0, 2)) +
      '<small><span data-guard-tip>' +
      e(threatLabel(id)) +
      '</span>' +
      [parent ? e(parent.label) : '', source ? e(source.source || 'Observation') : e(item.kind),
        source ? e(time(source.at)) : '', count ? count + ' matched TCP' : '']
        .filter(Boolean)
        .join(' · ') +
      '</small>';
  }
  tip.hidden = false;
  const left = x + tip.offsetWidth + 26 > innerWidth ? x - tip.offsetWidth - 14 : x + 14;
  tip.style.left = Math.max(9, Math.min(innerWidth - tip.offsetWidth - 12, left)) + 'px';
  tip.style.top =
    Math.max(9, y + tip.offsetHeight + 32 < innerHeight ? y + 14 : y - tip.offsetHeight - 12) + 'px';
}
function threatLabel(id) {
  const host = map.station(id)?.host;
  const label = host && threats?.label(host.id);
  return label ? (map.workloads.has(id) ? 'Host · ' : '') + label + ' · ' : '';
}
function listRow(id, title, note, tone) {
  return (
    '<button type="button" class="part-row" data-focus="' +
    e(id) +
    '"><span class="signal ' +
    e(tone) +
    '"></span><span>' +
    e(title) +
    '<small>' +
    e(note) +
    '</small></span>' +
    icon('chevron') +
    '</button>'
  );
}
function nameFor(id) {
  const node = map.workloads.get(id);
  return node ? node.island.label + ' / ' + node.label : map.nodes.get(id)?.label || 'Unavailable';
}
function coverage(id) {
  const state = network.coverage.get(id);
  if (map.nodes.get(id)?.host?.source === 'offline') return 'Imported snapshot';
  if (!network.observed)
    return network.state === 'pending' ? 'Waiting for a network sample' : 'Connection data unavailable';
  if (state === 'partial') return 'Partial visibility';
  if (state === 'observed') return 'Observed';
  return 'No socket visibility';
}
function linkDetails(id) {
  let body = '';
  const renderPeer = ([peer, count]) =>
    listRow(
      peer,
      nameFor(peer),
      count ? count + ' established TCP' : 'Shared network',
      'wire-' + (count ? 'tcp' : 'lan'),
    );
  if (id === 'connections') {
    body = map.islands
      .filter((s) => s.host)
      .map((s) =>
        listRow(
          s.id,
          s.label,
          coverage(s.id),
          network.coverage.get(s.id) === 'observed' ? 'healthy' : 'idle',
        ),
      )
      .join('');
    for (const pair of network.pairs) {
      body +=
        '<div class="matched-pair">' +
        listRow(pair.a, nameFor(pair.a), pair.count + ' established TCP', 'wire-tcp') +
        listRow(pair.b, nameFor(pair.b), 'Other endpoint', 'wire-tcp') +
        '</div>';
    }
    if (network.truncated) body += '<p>Showing the busiest matched pairs.</p>';
    if (!network.pairs.length)
      body += !network.observed || !network.coverage.size || [...network.coverage.values()].some(s => s !== 'observed')
        ? '<p>Incomplete coverage. Connections may be missing.</p>'
        : '<p>No matched TCP connections in this sample. Short connections can be missing.</p>';
  } else if (map.workloads.has(id) || map.nodes.get(id)?.host) {
    const workload = map.workloads.has(id),
      island = map.station(id);
    const peers = workload ? network.peers(id) : network.serverPeers(id);
    const observed = [...peers].filter(([,count]) => count);
    const shared = [...peers].filter(([,count]) => !count);
    const visible = (observed.length ? '<h3>Matched TCP</h3>' + observed.map(renderPeer).join('') : '') +
      (shared.length ? '<h3>Shared membership</h3>' + shared.map(renderPeer).join('') : '');
    const local = workload
      ? 0
      : network.pairs
          .filter((p) => map.station(p.a).id === id && map.station(p.b).id === id)
          .reduce((n, p) => n + p.count, 0);
    body =
      '<div class="wire-summary"><strong>Connections</strong><small>' +
      e(coverage(island.id)) +
      (network.at ? ' · ' + e(new Date(network.at * 1000).toLocaleTimeString()) : '') +
      '</small></div>' +
      visible +
      (local ? '<p>' + local + ' matched within this server.</p>' : '') +
      (!visible && !local ? network.observed && network.coverage.get(island.id) === 'observed'
        ? '<small>No matched peers in this sample.</small>' : '<small>Peer activity unknown.</small>' : '');
  }
  return body;
}
let extraInfo = null;
async function loadInspection(id) {
  const snapshot = data;
  if (snapshot.schema !== 'eden.overview/v1') return;
  const work = map.workloads.get(id);
  const revision = work?.host.revision;
  const pending = { id, revision };
  extraInfo = pending;
  try {
    let extra;
    if (revision) {
      const result = await window.edenApi.observation(revision, work.row.id);
      if (result.revision !== revision || result.workload.id !== work.row.id) return;
      pending.row = result.workload;
    } else if (id === 'evidence') extra = { evidence: await window.edenApi.evidence() };
    else if (id === 'projects' || id === 'worker') extra = await window.edenApi.tool(id);
    else return;
    if (active !== id || extraInfo !== pending) return;
    if (extra) Object.assign(data, extra);
  } catch {
    if (active !== id || extraInfo !== pending) return;
    pending.error = true;
  }
  const focused = inspector.contains(document.activeElement) ? document.activeElement : null;
  inspection(id);
  if (focused && !focused.isConnected) {
    (
      [...inspector.querySelectorAll('button')].find(
        (item) =>
          item.getAttribute('data-open') === focused.getAttribute('data-open') &&
          item.className === focused.className,
      ) || inspector.querySelector('[data-close]')
    )?.focus({ preventScroll: true });
  }
}
// Keep a single reading order. Section links also work with the keyboard and short screens.
const workloadViews = new Map();
function sections(parts) {
  return '<nav class="inspect-sections" aria-label="Inspector sections">' +
    parts.map(([label, selector]) => `<button type="button" data-section="${selector}">${label}</button>`).join('') +
    '</nav>';
}
function inspection(id) {
  if (id === 'threats') return threats.render();
  let item = info(id),
    extra = '';
  const station = map.station(id);
  const island = station?.host && id === station.id;
  const view = workloadViews.get(id);
  if (island) {
    extra =
      '<div class="workload-bar"><h3>Workloads</h3><span role="status" class="workload-count"></span>' +
      (station.rows.length > 1
        ? '<input type="search" class="fleet-filter" placeholder="Find a workload" aria-label="Filter workloads" />'
        : '') + '</div>' +
      (window.Eden.isStale(station.host) ? '<p>Last known inventory · Stale</p>' : '') +
      '<div class="fleet-list">' +
      station.rows
        .map((row) =>
          listRow(
            boxKey(station.host, row),
            row.label,
            row.kind === 'service'
              ? 'System service · ' + (row.status || 'Unknown')
              : (row.status || row.health || 'Unknown') + ' · ' + amount(row.usage?.memory_bytes) + ' · ' + cpu(row.usage?.cpu_pct),
            row.health,
          ),
        )
        .join('') +
      '</div>';
  } else if (id === 'issues') {
    extra =
      '<section class="world-alerts">' +
      (!Array.isArray(data.host?.incidents) || item.state !== 'Current'
        ? '<p>Current findings unavailable.</p>' : !data.host.incidents.length ? '<p>No findings in this sample.</p>' : '') +
      (data.host?.incidents || [])
        .map(
          (a) =>
            '<details><summary>' +
            e(a.label) +
            '<small>' +
            e(a.project) +
            '</small></summary><p>' +
            e(a.detail) +
            '</p><button type="button" data-open="' + (a.project && a.project !== 'eden' ? 'projects' : 'infrastructure') + '">Open ' +
              (a.project && a.project !== 'eden' ? 'Projects' : 'checks') + '</button></details>',
        )
        .join('') +
      '</section>';
  } else if (id === 'evidence') {
    const trial = data.evidence;
    const ref = trial?.summary?.candidate || trial?.binding?.candidate || trial?.summary?.positive?.candidate;
    if (ref) extra = '<details><summary>Full candidate</summary><code>' + e(ref) + '</code></details>';
  } else if (id === 'eden') {
    const image = map.hosts.find((h) => h.coordinator || h.id === 'coordinator')?.image;
    if (image && item.kind.includes('Coordinator'))
      extra =
        '<details class="image-pin"><summary>Installed image</summary><code>' +
        e(image) +
        '</code></details>';
  }
  if (station?.host?.source === 'paired' && id === station.id) {
    const expanded =
      inspector.querySelector('.device-access[open] [data-revoke]')?.dataset.revoke === station.host.id;
    extra +=
      '<details class="device-access"' +
      (expanded ? ' open' : '') +
      '><summary>Paired device</summary>' +
      details([['Requested mode', station.host.observer_mode === 'foreground' ? 'Foreground' :
        station.host.observer_mode === 'install' ? 'Linux service' : 'Unknown'],
        ['Anonymous counts', station.host.threats_allowed === true ? 'Allowed' : station.host.threats_allowed === false ? 'Off' : 'Unknown'],
        ['Workload names', station.host.labels_included === true ? 'Shared' :
          station.host.labels_included === false ? 'Hidden' : 'Unknown']]) +
      '<p>Revoke access to stop reports and erase receiver history. The machine and any paid plan stay active.</p>' +
      (station.host.observer_mode === 'foreground'
        ? '<p>Stop the observer with Control-C in its Terminal.</p>'
        : '<details><summary>Remove the observer from the server</summary><p>In foreground mode, press Control-C. For a service, use the account that installed it.</p>' +
          '<p>User service</p><code>python3 -I ~/.local/share/eden-observer/observer.pyz remove</code>' +
          '<p>System service</p><code>python3 -I /var/lib/eden-observer/observer.pyz remove</code></details>') +
      '<button type="button" data-revoke="' +
      e(station.host.id) +
      '">Revoke device…</button></details>';
  }
  if (id === 'connections' || station?.host)
    extra += '<section class="link-details">' + linkDetails(id) + '</section>';
  if (station?.host)
    extra =
      '<div class="guard-slot" data-id="' +
      e(station.host.id) +
      '">' +
      threats.chip(station.host, id !== station.id) +
      '</div>' +
      extra;
  if (extraInfo?.id === id && extraInfo.error)
    extra = '<p role="status">Details unavailable. Showing the last summary.</p>' + extra;
  const pos = inspector.scrollTop;
  const query = view?.query || '';
  const focus = inspector.contains(document.activeElement) ? document.activeElement : null;
  inspector.innerHTML =
    (map.workloads.has(id)
      ? '<button class="back-server" data-focus="' +
        e(station.id) +
        '">' +
        icon('chevron') +
        ' ' +
        e(station.label) +
        '</button>'
      : '') +
    '<div class="inspect-title"><div><small>' +
    e(item.kind) +
    '</small><h2>' +
    e(item.name) +
    '</h2>' + (island ? '<small>Last success · ' + e(time(station.host.last_success || station.host.at)) + '</small>' : '') +
    '</div><button type="button" aria-label="Close inspector" data-close>' +
    icon('close') +
    '</button>' + (island ? sections([['Overview','.world-badge'],['Workloads','.workload-bar'],['Links','.link-details']]) : '') +
    '</div>' +
    badge(item.state) +
    details(item.items) +
    (item.note ? '<p>' + e(item.note) + '</p>' : '') +
    extra +
    '<footer>' +
    item.links
      .map(
        ([key, label]) =>
          '<button type="button" data-open="' + e(key) + '">' + e(label) + icon('chevron') + '</button>',
      )
      .join('') +
    '</footer>';
  const filter = inspector.querySelector('.fleet-filter');
  if (filter) filter.value = query;
  if (island) {
    applyWorkloadFilter(query, station);
    const pinned = [...inspector.querySelectorAll('.fleet-list button')].find(row => row.dataset.focus === view?.selected);
    pinned?.setAttribute('aria-current', 'true');
    if (focus?.matches('.fleet-filter')) {
      filter?.focus({ preventScroll: true });
      filter?.setSelectionRange(focus.selectionStart, focus.selectionEnd);
    }
  }
  const header = inspector.querySelector('.inspect-title');
  inspector.style.setProperty('--pin', header.offsetHeight + 'px');
  inspector.scrollTop = pos;
}
function applyWorkloadFilter(value, station) {
  const match = value.toLowerCase().trim();
  let count = 0;
  for (const item of inspector.querySelectorAll('.fleet-list .part-row')) {
    item.hidden = !item.textContent.toLowerCase().includes(match);
    if (!item.hidden) count++;
  }
  inspector.querySelector('.workload-count').textContent = match && !count ? 'No matches' :
    match ? count + ' of ' + station.rows.length : !station.host.fleet?.at && !count ? 'Unavailable' : String(count);
}
function select(id) {
  if (id && !map.station(id) && !['connections', 'issues', 'threats'].includes(id)) return;
  if (!id) {
    dismiss();
    return;
  }
  if (id === 'fleet' && !map.hosts.length) {
    $('#add-server').click();
    return;
  }
  if (root.contains(document.activeElement) && !inspector.contains(document.activeElement))
    inspectorOpener = document.activeElement;
  hover('');
  hostMenu(false);
  const host =
    map.station(id)?.host ||
    (id === 'eden' ? map.hosts.find((h) => h.id === 'coordinator' || h.coordinator) : null);
  if (host && data.host?.id !== host.id) window.Eden.selectHost(host.id);
  if (active === 'threats' && id !== active) threats.close();
  const back = map.workloads.get(active)?.island?.id === id;
  if (id !== active && inspector.querySelector('.fleet-list')) {
    workloadViews.set(active, {
      query: inspector.querySelector('.fleet-filter')?.value || '',
      selected: map.workloads.has(id) ? id : workloadViews.get(active)?.selected,
      scroll: inspector.scrollTop,
    });
  }
  active = id;
  root.dataset.focused = id;
  world?.mark('');
  const focusId = id === 'threats' && threats.selected() ? 'host:' + threats.selected() : id;
  if (map.station(focusId)) world?.focus(focusId);
  else world?.unpin();
  atlas.focus(focusId);
  inspector.hidden = false;
  void loadInspection(id);
  inspection(id);
  inspector.scrollTop = back ? workloadViews.get(id)?.scroll || 0 : 0;
  updatePicker();
  if (keyed) (back && inspector.querySelector('.fleet-list [aria-current]') ||
    inspector.querySelector('[data-close]')).focus({ preventScroll: true });
}
function dismiss(reset = false) {
  const id = active;
  if (id === 'threats') threats.close();
  active = '';
  delete root.dataset.focused;
  inspector.hidden = true;
  if (reset || !id) world?.reset();
  else world?.unpin();
  atlas?.reset();
  hover('');
  updatePicker();
  if (keyed && id) {
    const opener = inspectorOpener?.isConnected && inspectorOpener.getClientRects().length
      ? inspectorOpener : stationButtons[id];
    if (opener?.getClientRects().length && !opener.closest('[inert]'))
      opener.focus({ preventScroll: true });
    else if (!root.contains(document.activeElement) || inspector.contains(document.activeElement))
      $('#host-picker').focus({ preventScroll: true });
  }
  inspectorOpener = null;
}
function point(id, x, y, zoom, collision) {
  const item = stationButtons[id];
  if (!item) return;
  item.style.transform =
    'translate3d(' + Math.round(x) + 'px,' + Math.round(y + 3) + 'px,0) translate(-50%,0)';
  item.hidden = !!collision || (zoom > 1.34 && !!active) || zoom > 2.2;
}
function command(key) {
  if (key.startsWith(':')) return select(key.slice(1));
  hover('');
  window.Eden.navigate(key);
}
inspector.addEventListener('click', (ev) => {
  const target = ev.target.closest('button');
  if (!target) return;
  if (target.dataset.section) {
    const section = inspector.querySelector(target.dataset.section);
    if (!section) return;
    if (target.dataset.section === '.world-badge' || target.dataset.section === '.guard-summary') inspector.scrollTop = 0;
    else {
      const header = inspector.querySelector('.inspect-title');
      const top = getComputedStyle(header).position === 'sticky'
        ? header.getBoundingClientRect().bottom : inspector.getBoundingClientRect().top;
      inspector.scrollTop += section.getBoundingClientRect().top - top - 8;
    }
    const field = section.querySelector('input,button,summary') || section;
    if (field === section) field.tabIndex = -1;
    field.focus({ preventScroll: true });
    return;
  }
  if (target.hasAttribute('data-close')) dismiss();
  else if (target.dataset.focus) select(target.dataset.focus);
  else if (target.dataset.open) command(target.dataset.open);
});
inspector.addEventListener('input', (ev) => {
  if (!ev.target.matches('.fleet-filter')) return;
  applyWorkloadFilter(ev.target.value, map.station(active));
  workloadViews.set(active, { ...workloadViews.get(active), query: ev.target.value });
});
function filterServers() {
  const text = $('#host-search').value.trim().toLowerCase();
  let count = 0;
  for (const entry of $('#host-options').querySelectorAll('button')) {
    if (!entry.dataset.hostId) continue;
    entry.hidden = !entry.textContent.toLowerCase().includes(text);
    if (!entry.hidden) count++;
  }
  $('#host-empty').hidden = !text || count > 0;
}
function controls() {
  const actions = $('#world-actions'),
    cam = $('#camera-tools');
  const shield = button('guard', 'Threats', 'bell', () =>
    active === 'threats' ? dismiss() : threats.open(),
  );
  actions.append(
    button('search', 'Find a tool · ⌘ K', 'search', () => $('#command-trigger').click()),
    shield,
    button('alerts', 'Review signals', 'bell', () => select('issues')),
    button('theme', 'Change lighting', 'moon', () => $('#theme-toggle').click()),
  );
  threats = createThreats({
    sections,
    inspector,
    button: shield,
    hosts: () => map.hosts,
    active: () => active,
    select,
    paint(alerts) {
      updatePicker();
      world?.threats(alerts);
      atlas?.threats(alerts);
      const current = over && tip.querySelector('[data-guard-tip]');
      if (current) current.textContent = threatLabel(over);
      for (const [id, node] of map.nodes) {
        if (!node.host) continue;
        const tag = stationButtons[id],
          alert = alerts.get(node.host.id);
        if (!tag) continue;
        tag.toggleAttribute('data-preview', !!alert?.preview);
        if (alert) {
          tag.dataset.risk = alert.level;
          tag.setAttribute(
            'aria-label',
            node.label + (alert.preview ? ' · Light test ' : ' · Threat level ') + alert.level,
          );
        } else {
          delete tag.dataset.risk;
          tag.removeAttribute('aria-label');
        }
      }
    },
  });
  dock.append(button('home', 'Fit environment', 'cube', dismiss));
  for (const [id, title, glyph] of [
    ['missions', 'Mission control', 'missions'],
    ['evidence', 'Evidence studio', 'evidence'],
    ['projects', 'Projects', 'projects'],
    ['settings', 'Controls', 'settings'],
  ]) {
    dock.append(button(id, title, glyph, () => command(id)));
  }
  const lab = button('labels', 'Station names', 'layers', () => {
    visible = !visible;
    lab.setAttribute('aria-pressed', String(visible));
    root.classList.toggle('no-labels', !visible);
    labels.style.display = visible ? '' : 'none';
    world?.mark('');
  });
  lab.setAttribute('aria-pressed', 'true');
  cam.append(
    lab,
    button('in', 'Zoom in', 'plus', () => camera()?.zoom(1.3)),
    button('out', 'Zoom out', 'minus', () => camera()?.zoom(0.77)),
    button('rotate', 'Automatic orbit', 'orbit', () => world?.cruise()),
    button('motion', 'Pause animations', 'pause', () => setPause(!paused)),
    button('fit', 'Reset view', 'focus', dismiss),
  );
  $('#scene-rotate').setAttribute('aria-pressed', 'false');
  $('#mode-flat').onclick = () => switchView('flat');
  $('#mode-3d').onclick = () => switchView('3d');
  $('#host-search').oninput = filterServers;
  $('#host-picker').onclick = () => hostMenu($('#host-list').hidden);
  $('#host-list').addEventListener('keydown', (event) => {
    if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
    const search = $('#host-search');
    const rows = [...document.querySelectorAll('#host-options button:not([hidden])')];
    if (!rows.length) return;
    if (event.target === search && event.key === 'Enter') {
      event.preventDefault();
      rows.find(row => row.dataset.hostId)?.click();
      return;
    }
    const index = rows.indexOf(event.target);
    if (!['ArrowDown', 'ArrowUp'].includes(event.key) &&
        (index < 0 || !['Home', 'End'].includes(event.key))) return;
    event.preventDefault();
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? rows.length - 1
      : index + (event.key === 'ArrowDown' ? 1 : -1);
    if (next < 0 && !search.hidden) search.focus();
    else rows[(next + rows.length) % rows.length].focus();
  });
  $('#host-options').onclick = (event) => {
    const item = event.target.closest('button');
    if (!item) return;
    hostMenu(false);
    $('#host-picker').focus({ preventScroll: true });
    if (item.dataset.hostId === '') dismiss(true);
    else select('host:' + item.dataset.hostId);
  };
  document.addEventListener('pointerdown', (event) => {
    if (!event.target.closest('#server-menu')) hostMenu(false);
  });
  $('#server-menu').addEventListener('focusout', (event) => {
    if (event.relatedTarget && !$('#server-menu').contains(event.relatedTarget)) hostMenu(false);
  });
  $('#connections').innerHTML = icon('network');
  $('#connections').onclick = () => (active === 'connections' ? dismiss() : select('connections'));
  setupServers({
    added: (id) => {
      if (map.nodes.has('host:' + id)) select('host:' + id);
    },
    closeMenu: () => hostMenu(false),
  });
  $('#leave-tool').addEventListener('click', () => command('overview'));
  const applyTheme = () => {
    const dark = document.documentElement.dataset.theme === 'dark';
    world?.theme(dark);
    $('#scene-theme').innerHTML = icon(dark ? 'sun' : 'moon');
  };
  new MutationObserver(applyTheme).observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['data-theme'],
  });
  applyTheme();
  document.addEventListener('pointerdown', () => {
    keyed = false;
    hover('');
  });
  document.addEventListener('keydown', (ev) => {
    keyed = true;
    if (document.querySelector('dialog[open],[popover]:popover-open') || ev.defaultPrevented) return;
    if (document.body.classList.contains('tool-open')) {
      if (
        ev.key === 'Escape' &&
        !document.querySelector('.es-expanded') &&
        !ev.target.closest('input,textarea,select') &&
        !document.querySelector('[role="dialog"]:not([hidden])')
      )
        command('overview');
      return;
    }
    if (ev.metaKey || ev.ctrlKey || ev.altKey) return;
    if (ev.key === 'Escape' && !$('#host-list').hidden) {
      hostMenu(false);
      $('#host-picker').focus();
      return;
    }
    if (ev.target.closest('input,textarea,select,summary,[contenteditable=true]')) {
      if (ev.key === 'Escape') ev.target.blur();
      return;
    }
    if (ev.key === 'Escape' && over) hover('');
    else if (ev.key === 'Escape' || ev.key === '0') dismiss(ev.key === '0');
    if (ev.key === '=' || ev.key === '+') camera()?.zoom(1.25);
    if (ev.key === '-') camera()?.zoom(0.8);
    if (ev.key.startsWith('Arrow')) {
      ev.preventDefault();
      const dx = Number(ev.key === 'ArrowRight') - Number(ev.key === 'ArrowLeft'),
        dy = Number(ev.key === 'ArrowDown') - Number(ev.key === 'ArrowUp');
      if (root.dataset.view === '3d' && !ev.shiftKey) world?.rotate(dx * 0.3, dy * 0.24);
      else camera()?.pan(-dx * 45, -dy * 45);
    }
    if (ev.key.toLowerCase() === 'l') lab.click();
    if (ev.key.toLowerCase() === 'f' && !ev.repeat) switchView(root.dataset.view === '3d' ? 'flat' : '3d');
  });
}
const motion = matchMedia('(prefers-reduced-motion: reduce)');
const surface = $('#world'),
  chart = $('#atlas');
let paused = false,
  progress = 0,
  destination = 0,
  animation = 0,
  previous = 0;
function preference(key, value) {
  try {
    if (value === undefined) return localStorage.getItem('eden-' + key);
    localStorage.setItem('eden-' + key, value);
  } catch {}
}
function camera() {
  return root.dataset.view === 'flat' ? atlas : world;
}
function setPause(next) {
  paused = next;
  world?.pause(paused);
  root.classList.toggle('motion-off', paused);
  preference('pause', String(next));
  const btn = $('#scene-motion'),
    title = next ? 'Resume animations' : 'Pause animations';
  btn.setAttribute('aria-pressed', String(next));
  btn.setAttribute('aria-label', title);
  btn.dataset.tip = title;
  btn.innerHTML = icon(next ? 'play' : 'pause');
}
function ease(t) {
  const n = Math.min(1, Math.max(0, t));
  return n * n * (3 - 2 * n);
}
function renderView() {
  const moving = progress !== destination;
  const amount = ease(progress);
  const unfold = ease((progress - 0.38) / 0.62);
  surface.style.opacity = 1 - ease((progress - 0.4) / 0.37);
  labels.style.opacity = 1 - ease(progress / 0.24);
  chart.style.opacity = ease((progress - 0.34) / 0.37);
  chart.style.setProperty('--unfold', 0.19 + unfold * 0.81);
  chart.style.setProperty('--routes', ease((progress - 0.4) / 0.6));
  world?.flatten(amount, atlas.anchors());
  root.dataset.transition = moving ? 'active' : 'idle';
  for (const node of [surface, labels, chart]) {
    const hidden = moving || (node === chart ? !destination : !!destination);
    node.toggleAttribute('inert', hidden);
    node.setAttribute('aria-hidden', String(hidden));
  }
}
function compress(now) {
  animation = 0;
  const delta = Math.max(0, now - previous) / 430;
  previous = now;
  progress =
    motion.matches || paused
      ? destination
      : destination
        ? Math.min(1, progress + delta)
        : Math.max(0, progress - delta);
  renderView();
  if (progress !== destination) animation = requestAnimationFrame(compress);
}
async function startWorld(instant) {
  try {
    const { createWorld } = await import('./world.js');
    if (requestedView !== '3d' || document.body.classList.contains('tool-open')) return;
    world = createWorld({
      canvas: surface, point, hover, select, initial: map, onLoss: fallback,
      onOrbit: (on) => $('#scene-rotate').setAttribute('aria-pressed', String(on)),
    });
    if (!world) return fallback();
    world.pause(paused);
    switchView('3d', instant);
    if (active && map.station(active)) world.focus(active);
    threats.update(true);
    redrawLinks();
  } catch (error) {
    console.warn('3D rendering unavailable', error.message);
    fallback();
  } finally {
    loadingWorld = null;
    $('#world-loading').hidden = true;
  }
}
function switchView(value, instant = false) {
  requestedView = value;
  if (value === '3d' && !world) {
    if (!$('#mode-3d').disabled && !loadingWorld) loadingWorld = startWorld(instant);
    return;
  }
  destination = value === 'flat' ? 1 : 0;
  if (!instant && world) preference('view', value);
  if (!instant && root.dataset.view === value) return;
  hostMenu(false);
  hover('');
  world?.cancel();
  atlas.cancel();
  root.dataset.view = value;
  $('#mode-flat').setAttribute('aria-pressed', String(!!destination));
  $('#mode-3d').setAttribute('aria-pressed', String(!destination));
  if (animation) cancelAnimationFrame(animation);
  if (instant || motion.matches || paused) progress = destination;
  previous = performance.now();
  compress(previous);
}
function fallback() {
  world = null;
  $('#mode-3d').disabled = true;
  $('#mode-3d').title = '3D requires WebGL. Reload after restoring graphics acceleration.';
  switchView('flat', true);
}
function hostMenu(show) {
  $('#host-picker').setAttribute('aria-expanded', String(show));
  $('#host-list').hidden = !show;
  if (show) {
    hover('');
    filterServers();
    if (keyed) {
      const entry = $('#host-search').hidden
        ? $('#host-options button[aria-pressed=true]:not([hidden])') || $('#host-options button:not([hidden])')
        : $('#host-search');
      entry?.focus();
    }
  } else $('#host-search').value = '';
}
function stations() {
  for (const [id, item] of Object.entries(stationButtons))
    if (!map.nodes.has(id)) {
      item.remove();
      delete stationButtons[id];
      delete names[id];
    }
  for (const [id, node] of map.nodes) {
    const name = node.label;
    names[id] = name;
    if (stationButtons[id]) {
      stationButtons[id].textContent = name;
      if (node.color) stationButtons[id].style.setProperty('--island', node.color);
      continue;
    }
    const b = document.createElement('button');
    b.textContent = name;
    b.className = 'station-label';
    b.dataset.node = id;
    if (node.host) {
      b.dataset.host = node.host.id;
      b.style.setProperty('--island', node.color);
    }
    b.addEventListener('click', () => select(id));
    const show = () => {
      const r = b.getBoundingClientRect();
      hover(id, r.left + r.width * 0.5, r.top);
      world?.mark(id);
    };
    b.addEventListener('mouseenter', show);
    b.addEventListener('focus', () => {
      if (keyed) show();
    });
    b.addEventListener('blur', () => {
      hover('');
      world?.mark('');
    });
    b.addEventListener('mouseleave', () => {
      hover('');
      world?.mark('');
    });
    labels.append(b);
    stationButtons[id] = b;
  }
}
function updatePicker() {
  $('#scene-guard')?.setAttribute('aria-pressed', String(active === 'threats'));
  const h = map.station(active)?.host;
  const total = map.hosts.length;
  $('#host-name').textContent =
    h?.hostname || (total ? (total === 1 ? map.hosts[0].hostname : total + ' servers') : 'Add a server');
  const current = h ? [h] : map.hosts;
  const fresh = current.filter((item) => item.health === 'healthy' && !window.Eden.isStale(item)).length;
  const failed =
    data.readFailed ||
    current.some((item) => item.refresh_failed) ||
    (!h && (data.sync?.state === 'unavailable' || data.profiles_available === false));
  const good = !failed && fresh > 0 && fresh === current.length;
  const notice = $('#refresh-notice');
  notice.hidden = !failed;
  notice.textContent = !failed
    ? ''
    : data.readFailed
      ? 'Console refresh failed. Showing the last observations.'
      : data.sync?.message || 'A source could not be refreshed. Check the server list.';
  const last = current.find((item) => item.refresh_failed) || h || current[0];
  if (failed && last) notice.textContent += ' ' + last.hostname + ' · Last sample ' + time(last.at);
  const status = $('#world-status');
  const response = current.map((item) => threats?.defense(item.id)).filter(Boolean);
  const summary = response.length > 1 ? response.length + ' responses' : response[0];
  status.innerHTML =
    '<i class="signal ' +
    (good ? 'healthy' : 'stale') +
    '"></i>' +
    (failed
      ? 'Refresh failed'
      : summary ||
        (good
          ? 'Read-only'
          : !total
            ? 'Offline'
            : current.length > 1
              ? fresh + ' current'
              : 'Check observation'));
  status.title = failed ? notice.textContent : summary || 'Read-only observation';
  const options = $('#host-options');
  $('#host-search').hidden = total < 5;
  if (total < 5) $('#host-search').value = '';
  const html =
    (data.profiles_available === false
      ? '<p>Server profiles could not be read. Check the local profile files and their permissions.</p>'
      : '') +
    (total
      ? '<button type="button" data-host-id="" aria-pressed="' + !h + '">Whole environment</button>'
      : '') +
    map.islands
      .filter((s) => s.host)
      .map(
        (s) =>
          '<button type="button" data-host-id="' +
          e(s.host.id) +
          '" aria-pressed="' +
          (s.host.id === h?.id) +
          '"><span class="host-swatch" style="--island:' +
          s.color +
          '"></span>' +
          e(s.label) +
          '<small>' +
          e(s.host.source || s.host.system_name || 'Not observed') +
          ' · ' +
          s.rows.length +
          ' workloads · ' +
          (s.host.refresh_failed ? 'Refresh failed · ' : !s.host.at ? 'Unreadable · ' :
            window.Eden.isStale(s.host) ? 'Stale · ' : 'Current · ') +
          e(time(s.host.at)) +
          '</small></button>',
      )
      .join('');
  if (options.innerHTML !== html) {
    const selected = options.contains(document.activeElement) ? document.activeElement.dataset.hostId : undefined;
    options.innerHTML = html;
    if (!total && data.profiles_available !== false) options.innerHTML = '<p>No servers connected.</p>';
    filterServers();
    if (selected !== undefined) {
      const match = [...options.querySelectorAll('button')].find(row => row.dataset.hostId === selected && !row.hidden);
      (match || $('#host-picker')).focus({ preventScroll: true });
    }
  }
  $('#scene-alerts').classList.toggle('has-alert', Boolean(data.host?.incidents?.length));
}
function redrawLinks() {
  network = connections(map, report);
  world?.linkMap(network);
  atlas.linkMap(network);
  $('#connections').classList.toggle('has-links', network.pairs.length > 0);
  $('#connections').title = network.pairs.length
    ? network.pairs.length + ' matched pairs'
    : 'Inspect connections';
  if (active === 'connections') {
    const focused = inspector.contains(document.activeElement) ? document.activeElement : null;
    const peer = focused?.dataset.focus;
    inspection(active);
    if (focused)
      (
        [...inspector.querySelectorAll('[data-focus]')].find((item) => item.dataset.focus === peer) ||
        inspector.querySelector('[data-close]')
      ).focus({ preventScroll: true });
  } else {
    const panel = inspector.querySelector('.link-details');
    if (active && panel) {
      const next = linkDetails(active),
        focused = panel.contains(document.activeElement) ? document.activeElement?.dataset.focus : null;
      if (next !== panel.innerHTML) {
        panel.innerHTML = next;
        if (focused)
          (
            [...panel.querySelectorAll('button')].find((item) => item.dataset.focus === focused) ||
            inspector.querySelector('[data-close]')
          ).focus({ preventScroll: true });
      }
    }
  }
}
function expire() {
  if (
    report?.at &&
    (Date.now() / 1000 - report.at >= Math.min(report.ttl || 45, 45) || report.at > Date.now() / 1000 + 5)
  ) {
    report = null;
    redrawLinks();
  }
  if (map) updatePicker();
  if (active === 'evidence' && data.evidence?.fresh && data.evidence.expires <= Date.now() / 1000) {
    data.evidence.fresh = false;
    inspection(active);
  }
}
async function poll() {
  if (!map || document.hidden || checking || document.body.classList.contains('tool-open')) return;
  checking = true;
  try {
    report = await window.edenApi.connections();
  } catch {
    if (report?.at && Date.now() / 1000 - report.at >= 45) report = null;
  } finally {
    checking = false;
    redrawLinks();
  }
}
function refresh(state) {
  data = state;
  map = topology(state);
  for (const id of workloadViews.keys()) if (!map.nodes.has(id)) workloadViews.delete(id);
  if (active && !['issues', 'connections', 'threats'].includes(active) && !map.station(active)) dismiss(true);
  stations();
  if (!started) {
    started = true;
    controls();
    atlas = createAtlas({ svg: chart, hover, select });
    atlas.update(map);
    setPause(preference('pause') === 'true');
    const initialView = preference('view') === 'flat' ? 'flat' : '3d';
    if (initialView === '3d' && document.body.classList.contains('tool-open')) {
      requestedView = initialView;
      $('#world-loading').hidden = true;
    } else {
      switchView(initialView, true);
      if (initialView === 'flat') $('#world-loading').hidden = true;
    }
    poll();
    setInterval(poll, 5000);
    setInterval(expire, 5000);
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) {
        expire();
        redrawLinks();
        poll();
      }
    });
    window.addEventListener('hashchange', () => {
      if (!location.hash || location.hash === '#overview') {
        if (!world && requestedView === '3d') switchView('3d', true);
        redrawLinks();
        poll();
      }
    });
  } else {
    world?.update(map);
    atlas.update(map);
  }
  updatePicker();
  redrawLinks();
  threats.update(true);
  if (
    active &&
    active !== 'connections' &&
    !inspector.querySelector('details[open]') &&
    !inspector.contains(document.activeElement)
  ) {
    void loadInspection(active);
    inspection(active);
  }
}
document.addEventListener('eden-state', (ev) => refresh(ev.detail));
if (window.Eden?.state) refresh(window.Eden.state);
