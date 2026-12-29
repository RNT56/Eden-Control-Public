(() => {
  'use strict';
  const paths = {
    overview:
      '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    missions:
      '<path d="M14 4c3-1 6-1 6-1s0 3-1 6l-7 7-5-5 7-7Z"/><path d="m14 4-5 1-4 4 2 2m12-2-1 5-4 4-2-2M5 15c-2 2-2 5-2 5s3 0 5-2"/><circle cx="15" cy="8" r="1.5"/>',
    evidence:
      '<path d="M9 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-8M3 13h4l3-5 4 9 3-5h4"/><circle cx="18" cy="5" r="3"/>',
    projects: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18M8 9v11"/>',
    infrastructure:
      '<rect x="7" y="3" width="10" height="6" rx="1.5"/><rect x="2" y="16" width="7" height="5" rx="1"/><rect x="15" y="16" width="7" height="5" rx="1"/><path d="M12 9v4M5.5 16v-3h13v3"/>',
    settings:
      '<path d="M3 7h5m5 0h8M3 17h8m5 0h5"/><circle cx="10.5" cy="7" r="2.5"/><circle cx="13.5" cy="17" r="2.5"/>',
    lock: '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3M12 14v3"/>',
    shield: '<path d="m12 3 8 3v6c0 5-8 9-8 9s-8-4-8-9V6l8-3Z"/><path d="m8 12 3 3 5-6"/>',
    server:
      '<rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M6 6.5h1M6 17.5h1m4-11h7m-7 11h7"/>',
    search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4.5 4.5"/>',
    moon: '<path d="M20.5 13.2A8.6 8.6 0 0 1 10.8 3a9 9 0 1 0 9.7 10.2Z"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    menu: '<path d="M4 6h16M4 12h16M4 18h16"/>',
    refresh:
      '<path d="M20 7v5h-5M4 17v-5h5"/><path d="M6.1 6.1a8.3 8.3 0 0 1 12.6 1.8L20 12M4 12l1.3 4.1a8.3 8.3 0 0 0 12.6 1.8"/>',
    calendar:
      '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 3v4m10-4v4M3 10h18m-14 4h3m4 0h3m-10 3h3"/>',
    arrow: '<path d="M5 12h14m-5-5 5 5-5 5"/>',
    arrowUp: '<path d="M6 18 18 6M6 6h12v12"/>',
    cpu: '<rect x="6" y="6" width="12" height="12" rx="2"/><rect x="9" y="9" width="6" height="6" rx="1"/><path d="M9 3v3m6-3v3M9 18v3m6-3v3M3 9h3m-3 6h3m12-6h3m-3 6h3"/>',
    memory:
      '<rect x="3" y="7" width="18" height="10" rx="1.5"/><path d="M7 7V4m5 3V4m5 3V4M7 17v3m5-3v3m5-3v3M7 11v2m5-2v2m5-2v2"/>',
    disk: '<path d="m3 13 3-9h12l3 9v6a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-6Z"/><path d="M3 13h18m-5 3h2"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    check: '<path d="m5 12 4 4L19 6"/>',
    alert: '<path d="m12 3 10 18H2L12 3Z"/><path d="M12 9v5m0 3v.1"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v6m0-10v.1"/>',
    laptop: '<rect x="4" y="3" width="16" height="13" rx="1.5"/><path d="M2 20h20l-2-4H4l-2 4Z"/>',
    database:
      '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v7c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12v7c0 1.7 3.6 3 8 3s8-1.3 8-3v-7"/>',
    branch:
      '<circle cx="6" cy="4" r="2"/><circle cx="6" cy="20" r="2"/><circle cx="18" cy="6" r="2"/><path d="M6 6v12M18 8v3a5 5 0 0 1-5 5H6"/>',
    layers: '<path d="m12 3 10 5-10 5L2 8l10-5Zm-10 9 10 5 10-5M2 16l10 5 10-5"/>',
    eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>',
  };
  const icon = (name) =>
    `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[name] || paths.info}</svg>`;
  const esc = (value) =>
    String(value ?? '').replace(
      /[&<>"']/g,
      (char) =>
        ({
          '&': '&amp;',
          '<': '&lt;',
          '>': '&gt;',
          '"': '&quot;',
          "'": '&#39;',
        })[char],
    );
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const finite = (value) => typeof value === 'number' && Number.isFinite(value);
  const formats = new Map();
  function fmt(value, digits = 1) {
    if (!finite(value)) return '—';
    if (!formats.has(digits))
      formats.set(digits, new Intl.NumberFormat('en', { maximumFractionDigits: digits }));
    return formats.get(digits).format(value);
  }
  const bytes = (value) =>
    !finite(value)
      ? 'Unmeasured'
      : value >= 1024 ** 3
        ? `${fmt(value / 1024 ** 3)} GiB`
        : `${fmt(value / 1024 ** 2)} MiB`;
  const timestamp = (value) =>
    finite(value) && value > 0
      ? new Date(value * 1000).toLocaleString('en', {
          month: 'short',
          day: 'numeric',
          hour: '2-digit',
          minute: '2-digit',
        })
      : 'No sample received';
  const duration = (seconds) =>
    !finite(seconds)
      ? '—'
      : seconds >= 86400
        ? `${fmt(seconds / 86400)}d`
        : seconds >= 3600
          ? `${fmt(seconds / 3600)}h`
          : `${Math.floor(seconds / 60)}m`;
  const names = {
    overview: 'Environment',
    metrics: 'Resource history',
    missions: 'Mission control',
    evidence: 'Evidence studio',
    projects: 'Projects',
    infrastructure: 'Infrastructure',
    settings: 'Controls & settings',
  };
  let returnToMap = null;
  function focusPage() {
    $('#page-view').focus({ preventScroll: true });
    $('.main-shell').scrollTop = 0;
  }
  function initToolNavigation() {
    $('.skip-link').addEventListener('click', (event) => {
      event.preventDefault();
      focusPage();
    });
    const nav = $('.tool-nav');
    const select = $('.tool-select');
    const tools = {
      projects: 'Projects',
      missions: 'Missions',
      infrastructure: 'Infrastructure',
      metrics: 'Resources',
      evidence: 'Evidence',
      settings: 'Controls',
    };
    for (const [id, label] of Object.entries(tools)) {
      const link = document.createElement('a');
      link.href = '#' + id;
      link.title = names[id];
      link.setAttribute('aria-label', label);
      link.innerHTML = icon(id === 'metrics' ? 'cpu' : id) + '<span>' + label + '</span>';
      nav.append(link);
      select.add(new Option(label, id));
    }
    nav.addEventListener('keydown', (event) => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.isComposing) return;
      const links = [...nav.querySelectorAll('a')];
      const index = links.indexOf(event.target);
      if (index < 0) return;
      let next;
      if (event.key === 'Home') next = 0;
      else if (event.key === 'End') next = links.length - 1;
      else if (['ArrowDown', 'ArrowRight'].includes(event.key)) next = (index + 1) % links.length;
      else if (['ArrowUp', 'ArrowLeft'].includes(event.key)) next = (index - 1 + links.length) % links.length;
      else return;
      event.preventDefault();
      links[next].focus({ preventScroll: true });
    });
    select.addEventListener('change', () => window.Eden.navigate(select.value));
  }
  const pageState = { resource: 'cpu_pct', range: 24 };
  let state = null,
    current = 'overview',
    dispose = null,
    refreshing = null,
    queued = null,
    booted = false,
    pageRead = null,
    renderGeneration = 0,
    retryTimer = null,
    retries = 0,
    selectedHostId = null;
  const pages = new Map();
  const toast = (message, type = 'info') => {
    const region = $('#toast-region');
    if ([...region.children].some((item) => item.textContent === message)) return;
    if (region.childElementCount >= 3) region.firstElementChild.remove();
    const item = document.createElement('div');
    item.className = 'toast ' + type;
    item.innerHTML = `${icon(type === 'error' ? 'alert' : type === 'success' ? 'check' : 'info')}<span>${esc(message)}</span>`;
    region.append(item);
    setTimeout(() => item.remove(), 4800);
  };
  window.Eden = {
    get state() {
      return state;
    },
    get api() {
      return window.edenApi;
    },
    icon,
    escape: esc,
    toast,
    refresh,
    selectHost,
    isStale,
    navigate(page) {
      if (names[page]) {
        location.hash = page;
        if (current === page) render();
      }
    },
    register(name, page) {
      pages.set(name, page);
    },
  };
  function hostProfiles(snapshot = state) {
    return (Array.isArray(snapshot?.hosts) ? snapshot.hosts : []).filter(
      (host) => host && typeof host === 'object' && typeof host.id === 'string' && host.id.length > 0,
    );
  }
  function hostName(host) {
    return host?.hostname || host?.label || host?.id || 'Selected machine';
  }
  function coordinatorHost(host) {
    return host?.id === 'coordinator' || host?.coordinator === true;
  }
  function selectProfile(snapshot) {
    const profiles = hostProfiles(snapshot);
    if (!profiles.length) {
      selectedHostId = null;
      // Preserve older API snapshots until their profile array is available.
      snapshot.host = Array.isArray(snapshot.hosts) ? {} : snapshot.host || {};
      return;
    }
    let saved = selectedHostId;
    try {
      saved = localStorage.getItem('eden-host') || saved;
    } catch {}
    const defaultId =
      typeof snapshot.default_host === 'string'
        ? snapshot.default_host
        : snapshot.default_host?.id || snapshot.host?.id;
    const selected =
      profiles.find((host) => host.id === saved) ||
      profiles.find((host) => host.id === defaultId) ||
      profiles.find(coordinatorHost) ||
      profiles[0];
    snapshot.host = selected;
    selectedHostId = selected.id;
  }
  function selectHost(id) {
    if (typeof id !== 'string' || !state) return false;
    const selected = hostProfiles().find((host) => host.id === id);
    if (!selected) return false;
    state.host = selected;
    selectedHostId = id;
    try {
      localStorage.setItem('eden-host', id);
    } catch {}
    if (current !== 'overview') void render();
    document.dispatchEvent(new CustomEvent('eden-state', { detail: state }));
    return true;
  }
  function hydrateIcons(root = document) {
    $$('[data-icon]', root).forEach((item) => {
      item.innerHTML = icon(item.dataset.icon);
    });
  }
  function samples(host = state?.host || {}) {
    return (Array.isArray(host.samples) ? host.samples : [])
      .filter((item) => item && finite(item.at) && item.at > 0)
      .sort((a, b) => a.at - b.at);
  }
  function latest(host) {
    return samples(host).at(-1) || {};
  }
  function latestAt(host) {
    const last = latest(host);
    return finite(last.at) ? last.at : host.at;
  }
  function isStale(host) {
    const at = latestAt(host);
    return (
      !finite(at) ||
      host.refresh_failed ||
      state?.readFailed ||
      at <= 0 ||
      ['unavailable', 'stale'].includes(host.health) ||
      Date.now() / 1000 - at > (coordinatorHost(host) ? 660 : 900) ||
      at > Date.now() / 1000 + 120
    );
  }
  function statusBadge(text, status = '') {
    return `<span class="badge ${status}">${status === 'success' ? '<span class="status-dot"></span>' : ''}${esc(text)}</span>`;
  }
  function staleNotice(host) {
    return isStale(host)
      ? `<div class="stale-notice">${icon('clock')}<span>${finite(latestAt(host)) && latestAt(host) > 0 ? `Telemetry needs a fresh sample. Last measured ${esc(timestamp(latestAt(host)))}. Values below reflect that observation.` : 'No live telemetry received yet. Refresh once the private host observer is connected. Unavailable measurements remain unreported.'}</span></div>`
      : '';
  }
  function empty(title, detail, symbol = 'info') {
    return `<div class="empty-state">${icon(symbol)}<strong>${esc(title)}</strong><span>${esc(detail)}</span></div>`;
  }
  function pageHeading(eyebrow, title, detail, button = true) {
    return `<div class="page-heading"><div><div class="eyebrow">${esc(eyebrow)}</div><h1>${esc(title)}</h1><p>${esc(detail)}</p></div><div class="heading-actions"><span class="date-label">${icon('calendar')}${new Date().toLocaleDateString('en', { day: 'numeric', month: 'short', year: 'numeric' })}</span>${button ? `<button type="button" class="btn refresh-button">${icon('refresh')}Refresh</button>` : ''}</div></div>`;
  }
  function resourcePanel(host) {
    return `<section class="panel resource-panel"><header class="panel-header"><div><h2>Resource activity</h2><p>${esc(hostName(host))} · ${coordinatorHost(host) ? 'Coordinator measurements' : 'Read-only host measurements'}</p></div><div class="segmented" aria-label="Chart period">${[24, 48].map((hour) => `<button type="button" data-range="${hour}" aria-pressed="${pageState.range === hour}">${hour}h</button>`).join('')}</div></header><div class="chart-toolbar"><div class="segmented" aria-label="Resource metric">${[
      ['cpu_pct', coordinatorHost(host) ? 'Coordinator CPU' : 'CPU'],
      ['memory_bytes', coordinatorHost(host) ? 'Coordinator memory' : 'Host memory'],
      ['disk_available', 'Disk'],
    ]
      .map(
        ([key, label]) =>
          `<button type="button" data-resource="${key}" aria-pressed="${pageState.resource === key}" aria-label="${label}">${key === 'cpu_pct' ? 'CPU' : key === 'memory_bytes' ? 'Memory' : 'Disk'}</button>`,
      )
      .join(
        '',
      )}</div><span class="chart-legend"><i class="legend-line"></i>Measured</span></div><div class="chart-wrap" id="resource-chart-host"></div><div class="chart-detail" id="chart-detail"></div><footer class="panel-footer"><span>${samples(host).length} recorded observation${samples(host).length === 1 ? '' : 's'}</span><span>${esc(timestamp(latestAt(host)))}</span></footer></section>`;
  }
  function renderChart(host, retain = false) {
    const wrap = $('#resource-chart-host');
    if (!wrap) return;
    const key = pageState.resource;
    const divisor = key === 'memory_bytes' ? 1024 ** 2 : key === 'disk_available' ? 1024 ** 3 : 1;
    const unit = key === 'memory_bytes' ? 'MiB' : key === 'disk_available' ? 'GiB' : '%';
    const all = samples(host).filter((sample) => finite(sample[key]));
    const edge = all.length ? all.at(-1).at - pageState.range * 3600 : 0;
    const points = all.filter((sample) => sample.at >= edge);
    const previous = $('.chart-readings', wrap.parentElement);
    const expanded = retain && previous?.open;
    const pinned = expanded && previous.querySelector('input').dataset.at;
    const focusReading = expanded && previous.contains(document.activeElement);
    const refocusSlider = focusReading && document.activeElement.matches('input');
    previous?.remove();
    if (points.length < 2) {
      wrap.innerHTML = empty(
        'Trend unavailable',
        'At least two measured samples are needed to draw this chart.',
        'evidence',
      );
      $('#chart-detail').innerHTML = '';
      return;
    }
    const W = Math.max(220, wrap.clientWidth - 28),
      H = W < 500 ? 194 : 244,
      L = W < 500 ? 54 : 67,
      R = 16,
      T = 18,
      B = 33,
      right = W - R,
      bottom = H - B;
    const values = points.map((sample) => sample[key] / divisor),
      hi = Math.max(...values),
      lo = Math.min(...values);
    let min = 0,
      max =
        key === 'cpu_pct'
          ? Math.max(0.5, Math.ceil(hi * 2.35) / 2)
          : key === 'memory_bytes'
            ? Math.max(hi * 1.15, 1)
            : Math.ceil(hi * 1.02);
    if (key === 'disk_available') {
      min = Math.floor(Math.max(0, lo - (hi - lo) * 0.3 - 1));
      max = Math.max(max, min + 2);
    }
    if (!finite(max) || max <= min) max = min + 1;
    const t0 = points[0].at,
      t1 = points.at(-1).at;
    const x = (point) => L + ((point.at - t0) / (t1 - t0 || 1)) * (right - L);
    const y = (value) => bottom - ((value - min) / (max - min)) * (bottom - T);
    const coords = points.map((point, index) => [x(point), y(values[index])]);
    const line = coords
      .map(([a, b], index) => `${index ? 'L' : 'M'}${a.toFixed(2)},${b.toFixed(2)}`)
      .join(' ');
    const grid = Array.from({ length: 5 }, (_, index) => {
      const value = min + ((max - min) * index) / 4,
        Y = y(value);
      return `<line x1="${L}" y1="${Y}" x2="${right}" y2="${Y}" class="chart-gridline"/><text x="${L - 9}" y="${Y + 3}" text-anchor="end" class="chart-axis">${fmt(value, value < 10 ? 1 : 0)}${index === 4 && unit === '%' ? '%' : ''}</text>`;
    }).join('');
    const timeLabel = (at) =>
      new Date(at * 1000).toLocaleTimeString('en', {
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
      });
    const labels = Array.from({ length: 5 }, (_, index) => {
      if (W < 450 && index % 2) return '';
      const a = L + ((right - L) * index) / 4;
      return `<text x="${a}" y="${H - 9}" text-anchor="${index === 0 ? 'start' : index === 4 ? 'end' : 'middle'}" class="chart-axis">${timeLabel(t0 + ((t1 - t0) * index) / 4)}</text>`;
    }).join('');
    wrap.innerHTML = `<svg class="resource-chart" preserveAspectRatio="none" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(key === 'cpu_pct' ? 'CPU percent' : key === 'memory_bytes' ? (coordinatorHost(host) ? 'Coordinator memory in MiB' : 'Host memory in MiB') : 'Available disk in GiB')} across ${points.length} measured observations"><g>${grid}</g><path class="chart-area" d="${line} L${right},${bottom} L${L},${bottom}Z"/><path class="chart-path" d="${line}"/>${labels}<g class="chart-focus" visibility="hidden"><line class="chart-hover-line" y1="${T}" y2="${bottom}"/><circle r="3.5" class="chart-hover-dot"/></g><rect x="${L}" y="${T}" width="${right - L}" height="${bottom - T}" fill="transparent" class="chart-hit"/></svg><div class="chart-tooltip" hidden></div>`;
    const average = values.reduce((sum, value) => sum + value, 0) / values.length;
    $('#chart-detail').innerHTML =
      `<span>Latest<b>${fmt(values.at(-1))} ${unit}</b></span><span>Average<b>${fmt(average)} ${unit}</b></span><span>Peak<b>${fmt(hi)} ${unit}</b></span><span>Measured span<b>${duration(t1 - t0)}</b></span>`;
    const readings = document.createElement('details');
    readings.className = 'chart-readings';
    readings.innerHTML = '<summary>Explore all readings</summary><label>Observation <input type="range" min="0" max="' +
      (points.length - 1) + '" value="' + (points.length - 1) + '"></label><output></output>';
    const slider = $('input', readings);
    slider.addEventListener('eden-restore', (event) => {
      const index = points.findIndex((point) => point.at === Number(event.detail));
      if (index >= 0) slider.value = index;
      showReading();
    });
    const setPoint = (index) => {
      const [cx, cy] = coords[index];
      const focus = $('.chart-focus', wrap);
      focus.setAttribute('visibility', 'visible');
      $('line', focus).setAttribute('x1', cx);
      $('line', focus).setAttribute('x2', cx);
      $('circle', focus).setAttribute('cx', cx);
      $('circle', focus).setAttribute('cy', cy);
    };
    const showReading = () => {
      const index = Number(slider.value);
      slider.dataset.at = points[index].at;
      if (readings.open) setPoint(index);
      const text = timestamp(points[index].at) + ' · ' + fmt(values[index]) + ' ' + unit;
      slider.setAttribute('aria-valuetext', text);
      $('output', readings).textContent = text;
    };
    slider.oninput = showReading;
    const pinnedIndex = pinned ? points.findIndex((point) => point.at === Number(pinned)) : -1;
    if (pinnedIndex >= 0) slider.value = pinnedIndex;
    readings.open = Boolean(expanded);
    showReading();
    readings.ontoggle = () => {
      if (!readings.open) {
        $('.chart-focus', wrap)?.setAttribute('visibility', 'hidden');
        return;
      }
      showReading();
      if (readings.querySelector('table')) return;
      const table = document.createElement('table');
      table.innerHTML = '<thead><tr><th>Time</th><th>Value</th></tr></thead><tbody>' +
        points.map((point, i) => '<tr><td>' + esc(timestamp(point.at)) + '</td><td>' +
          esc(fmt(values[i]) + ' ' + unit) + '</td></tr>').join('') + '</tbody>';
      readings.append(table);
    };
    $('#chart-detail').after(readings);
    if (focusReading) (refocusSlider ? slider : $('summary', readings)).focus({ preventScroll: true });
    const svg = $('svg', wrap),
      hit = $('.chart-hit', wrap),
      focus = $('.chart-focus', wrap),
      tip = $('.chart-tooltip', wrap);
    function inspectReading(event) {
      const box = svg.getBoundingClientRect();
      const pointX = ((event.clientX - box.left) / box.width) * W;
      let closest = 0;
      coords.forEach((point, index) => {
        if (Math.abs(point[0] - pointX) < Math.abs(coords[closest][0] - pointX)) closest = index;
      });
      const [cx, cy] = coords[closest];
      setPoint(closest);
      tip.innerHTML = `${fmt(values[closest])} ${unit}<small>${esc(timestamp(points[closest].at))}</small>`;
      tip.hidden = false;
      tip.style.left = `${Math.min(wrap.clientWidth - 125, Math.max(15, (cx / W) * box.width))}px`;
      tip.style.top = `${Math.max(5, (cy / H) * box.height - 45)}px`;
    }
    hit.addEventListener('pointermove', inspectReading);
    hit.addEventListener('pointerdown', inspectReading);
    hit.addEventListener('pointerleave', () => {
      if (readings.open) showReading();
      else focus.setAttribute('visibility', 'hidden');
      tip.hidden = true;
    });
  }
  function operationalDetails(host) {
    const gates = Array.isArray(host.gates) ? host.gates : [],
      incidents = Array.isArray(host.incidents) ? host.incidents : [];
    return `<div class="infra-detail-grid"><section class="panel"><header class="panel-header"><div><h2>${coordinatorHost(host) ? 'Promotion gates' : 'Observation boundaries'}</h2></div>${statusBadge(`${gates.length} reported`)}</header><div class="gate-disclosures">${gates.map((gate) => `<details class="gate-disclosure"><summary><span class="disclosure-chevron">${icon('arrow')}</span><strong>${esc(gate.label || gate.id)}</strong>${statusBadge(gate.state === 'open' ? 'Verified' : gate.state === 'observing' ? 'Observing' : 'On hold', gate.state === 'open' ? 'success' : gate.state === 'observing' ? '' : 'warning')}</summary><div class="gate-reasons">${(gate.reasons || []).length ? (gate.reasons || []).map((reason) => `<p>${esc(reason)}</p>`).join('') : '<p>No detailed reason was reported.</p>'}</div></details>`).join('') || empty('No gate evidence reported', 'Missing readiness data remains unverified.', 'shield')}</div><div class="observation-note">${icon('shield')}${coordinatorHost(host) ? 'Promotion remains a separate human decision.' : 'This machine profile grants observation access only.'}</div></section><section class="panel"><header class="panel-header"><div><h2>Open findings</h2></div>${statusBadge(incidents.length + ' reported', incidents.length ? 'warning' : '')}</header><div class="all-findings">${incidents.map((item) => `<article class="full-finding"><div><strong>${esc(item.label || 'Operator finding')}</strong>${statusBadge(item.project || 'Host')}</div><p>${esc(item.detail || 'No detail was reported.')}</p></article>`).join('') || (!Array.isArray(host.incidents) || isStale(host) ? '<p>Current findings unavailable.</p>' : '<p>No open findings.</p>')}</div></section></div>`;
  }
  function forecast(host) {
    const rows = samples(host).filter(
      (sample) => finite(sample.disk_available) && sample.disk_available >= 0,
    );
    const first = rows[0],
      last = rows.at(-1);
    const total = finite(host.disk_total) && host.disk_total > 0 ? host.disk_total : null;
    if (!last || !total || last.disk_available > total) return 'Disk outlook unavailable.';
    if (isStale(host)) return 'Forecast paused until a fresh measurement is available.';
    if (host.health !== 'healthy') return 'Forecast waits for a fresh, healthy host observation.';
    const coordinator = coordinatorHost(host);
    const reserve = coordinator ? Math.max(total * 0.2, 10 * 1024 ** 3) + 2 * 1024 ** 3 : 0;
    const room = last.disk_available - reserve;
    const note = coordinator
      ? bytes(Math.max(0, room)) + ' above the passive coordinator reserve.'
      : bytes(last.disk_available) + ' available on this read-only machine profile.';
    if (room <= 0)
      return coordinator
        ? 'The passive coordinator disk reserve has been reached.'
        : 'The latest observation reports no available disk space.';
    if (rows.length < 13 || last.at - first.at < 3600)
      return note + ' An hour of readings is needed to estimate disk use.';
    if (
      rows.some(
        (sample, index) =>
          sample.disk_available > total || (index > 0 && sample.at - rows[index - 1].at > 660),
      )
    )
      return note + ' A gap or inconsistent observation prevents forecasting.';
    const times = rows.map((sample) => (sample.at - first.at) / 3600);
    const mean = (arr) => arr.reduce((a, b) => a + b, 0) / arr.length;
    const center = mean(times),
      average = mean(rows.map((sample) => sample.disk_available));
    const slope =
      rows.reduce(
        (value, sample, index) => value + (times[index] - center) * (sample.disk_available - average),
        0,
      ) / times.reduce((value, time) => value + (time - center) ** 2, 0);
    const noise = Math.sqrt(
      mean(
        rows.map((sample, index) => (sample.disk_available - average - slope * (times[index] - center)) ** 2),
      ),
    );
    if (!Number.isFinite(slope) || Math.abs(slope) * times.at(-1) < Math.max(noise * 2, 1024 ** 2))
      return note + ' No stable disk trend yet.';
    return (
      note +
      ' At the observed rate, available space in one hour would be about ' +
      bytes(Math.min(total, Math.max(0, last.disk_available + slope))) +
      '.'
    );
  }
  function overview(container, data) {
    const host = data.host || {};
    container.innerHTML =
      pageHeading(
        hostName(host),
        'Resource history',
        '',
      ) +
      staleNotice(host) +
      resourcePanel(host) +
      '<p class="observation-note">' +
      icon('disk') +
      esc(forecast(host)) +
      '</p>';
    wireCommon(container, host);
    renderChart(host);
    const chart = $('#resource-chart-host', container);
    let width = chart.clientWidth;
    const observer = new ResizeObserver(() => {
      if (!chart.isConnected || chart.clientWidth === width) return;
      width = chart.clientWidth;
      renderChart(host, true);
    });
    observer.observe(chart);
    return () => observer.disconnect();
  }
  function infrastructure(container, data) {
    const host = data.host || {};
    const coordinator = coordinatorHost(host);
    const stamp = coordinator
      ? host.fleet?.containers?.find((container) => container.project === 'eden')
      : null;
    const history = coordinator
      ? stamp && finite(stamp.started_at) && stamp.started_at > 0
        ? 'Coordinator started ' +
          timestamp(stamp.started_at) +
          (finite(stamp.restarts) && stamp.restarts >= 0
            ? ' · ' + stamp.restarts + ' restarts.'
            : ' · Restart count unavailable.')
        : 'No coordinator start record has been observed.'
      : 'Read-only machine observations · ' +
        (host.system_name ||
          host.system?.distribution ||
          host.system?.family ||
          'System details unavailable');
    container.innerHTML =
      pageHeading(hostName(host), coordinator ? 'Deployment checks' : 'Machine observations', history) +
      staleNotice(host) +
      operationalDetails(host);
    wireCommon(container);
  }
  function wireCommon(container, host) {
    $$('.refresh-button', container).forEach((button) => button.addEventListener('click', () => refresh()));
    $$('[data-resource]', container).forEach((button) =>
      button.addEventListener('click', () => {
        pageState.resource = button.dataset.resource;
        $$('[data-resource]', container).forEach((item) =>
          item.setAttribute('aria-pressed', String(item === button)),
        );
        renderChart(host || {});
      }),
    );
    $$('[data-range]', container).forEach((button) =>
      button.addEventListener('click', () => {
        pageState.range = Number(button.dataset.range);
        $$('[data-range]', container).forEach((item) =>
          item.setAttribute('aria-pressed', String(item === button)),
        );
        renderChart(host || {});
      }),
    );
  }
  async function render() {
    if (!state) return;
    const generation = ++renderGeneration;
    pageRead?.abort();
    pageRead = new AbortController();
    const { signal } = pageRead;
    const previous = $('#page-view .page-content');
    const shell = $('.main-shell');
    const controlKey = (el) => el.dataset.resource || el.dataset.range || el.id ||
      (el.matches('input[type=range]') ? 'reading' : el.textContent.trim());
    const focused = document.activeElement;
    const focusKey = previous?.contains(focused) ? controlKey(focused) : null;
    const scroll = shell.scrollTop;
    const open = previous ? $$('details[open] > summary', previous).map(controlKey) : [];
    const sample = previous?.querySelector('.chart-readings input')?.dataset.at;
    const requested = location.hash.slice(1).split('?')[0];
    const from = current;
    current = Object.hasOwn(names, requested) ? requested : 'overview';
    if (from === 'overview' && current !== from)
      returnToMap = $('#environment').contains(focused) ? focused : null;
    if (dispose) {
      try {
        dispose();
      } catch {}
      dispose = null;
    }
    for (const link of $$('.tool-nav a')) {
      if (link.hash === '#' + current) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
    $('.tool-select').value = current;
    document.title = `${names[current]} · Eden Control`;
    const active = current !== 'overview';
    document.body.classList.toggle('tool-open', active);
    document.querySelector('.main-shell').inert = !active;
    document.querySelector('#environment').inert = active;
    if (!active) {
      $('#page-view').replaceChildren();
      if (from !== current) {
        const origin = returnToMap?.isConnected && returnToMap.getClientRects().length
          ? returnToMap : $('#host-picker');
        origin.focus({ preventScroll: true });
        returnToMap = null;
      }
      return;
    }
    const retain = previous?.dataset.loaded === current && current !== 'evidence' &&
      previous.dataset.host === (state.host?.id || '');
    if (!retain) shell.scrollTop = 0;
    const target = document.createElement('div');
    target.className = 'page-content';
    target.dataset.host = state.host?.id || '';
    $('#page-view').replaceChildren(target);
    if (current !== from) focusPage();
    try {
      // Keep the map independent of the operator tools and evidence viewer.
      // A newer navigation may finish while this module is loading.
      if (!pages.has(current)) {
        if (current === 'evidence') await import('./replay.js');
        else await import('./mission.js');
        if (generation !== renderGeneration) return;
      }
      const page = pages.get(current);
      if (page) {
        let detail = state;
        if (state.schema === 'eden.overview/v1') {
          if (['metrics', 'infrastructure'].includes(current) && state.host?.revision) {
            const selected = state.host;
            const observation = await window.edenApi.observation(selected.revision, undefined, signal);
            detail = { ...state, host: { ...observation.host, refresh_failed: selected.refresh_failed } };
          } else if (['missions', 'projects', 'settings'].includes(current)) {
            detail = { ...state, ...(await window.edenApi.tool(current, signal)) };
          }
        }
        if (generation !== renderGeneration) return;
        const result = await page.render(target, detail, signal);
        target.dataset.loaded = current;
        if (retain && generation === renderGeneration) {
          for (const summary of $$('details > summary', target))
            if (open.includes(controlKey(summary))) summary.parentElement.open = true;
          const slider = target.querySelector('.chart-readings input');
          if (slider && sample != null && open.includes('Explore all readings')) {
            slider.dispatchEvent(new CustomEvent('eden-restore', { detail: sample }));
          }
          shell.scrollTop = scroll;
          if (focusKey && document.activeElement === document.body)
            $$('button, summary, input', target).find((el) => controlKey(el) === focusKey)?.focus({ preventScroll: true });
        }
        if (typeof result === 'function') {
          if (generation === renderGeneration) dispose = result;
          else result();
        }
      } else
        target.innerHTML =
          pageHeading('Workspace', names[current], 'This view is being connected to its local data.') +
          empty('View is unavailable', 'Return to Overview to inspect the current measured state.');
    } catch (error) {
      if (signal.aborted) return;
      target.innerHTML =
        pageHeading('Workspace', names[current], 'The view could not be loaded.') +
        empty(
          'This view needs another look',
          error.message || 'An unexpected local error occurred.',
          'alert',
        );
    }
  }
  function refresh(options = {}) {
    if (!window.edenApi?.ready) return;
    if (refreshing) {
      // A manual read or completed action needs a snapshot taken after it.
      if (!options.background) queued = {
        quiet: Boolean(options.quiet && (queued?.quiet ?? true)),
        silent: Boolean(options.silent && (queued?.silent ?? true)),
      };
      return refreshing;
    }
    refreshing = drain(options);
    return refreshing;
  }
  async function drain(options) {
    $$('.refresh-button').forEach((button) => (button.disabled = true));
    try {
      do {
        queued = null;
        await readState(options);
        options = queued;
      } while (options);
    } finally {
      refreshing = null;
      $$('.refresh-button').forEach((button) => (button.disabled = false));
    }
  }
  async function readState(options) {
    try {
      const next = await window.edenApi.state();
      if (!next || typeof next !== 'object') throw new Error('The local API did not return workspace state.');
      for (const host of hostProfiles(next)) {
        const source = coordinatorHost(host) ? 'coordinator' : host.source === 'paired' ? 'receiver' : null;
        if (source && next.sync?.[source] === 'unavailable') {
          host.refresh_failed = true;
          host.last_refresh = next.sync.at;
        }
      }
      selectProfile(next);
      clearTimeout(retryTimer);
      retries = 0;
      const same =
        state &&
        !state.readFailed &&
        !next.readFailed &&
        next.schema === 'eden.overview/v1' &&
        state.host?.id === next.host?.id &&
        next.hosts.length === state.hosts.length &&
        next.hosts.every(
          (host, i) =>
            host.revision &&
            host.revision === state.hosts[i].revision &&
            host.refresh_failed === state.hosts[i].refresh_failed,
        ) &&
        next.profiles_available === state.profiles_available &&
        JSON.stringify(next.sync) === JSON.stringify(state.sync);
      document.body.classList.remove('auth-failed');
      if (same && options.background) {
        // The scene and open inspectors still refer to this object.
        state.observed_at = next.observed_at;
        return;
      }
      state = next;
      if (!booted || !options.quiet || current === 'metrics' || current === 'infrastructure') await render();
      document.dispatchEvent(new CustomEvent('eden-state', { detail: state }));
      if (!options.quiet && !options.silent && booted && state.sync?.state !== 'unavailable')
        toast('Workspace observations refreshed.', 'success');
      booted = true;
    } catch (error) {
      // Retry transient GET failures twice, then return to the ordinary poll.
      // Confirmation requests never use this path.
      clearTimeout(retryTimer);
      if (retries < 2 && (!error.status || error.status >= 500)) {
        retryTimer = setTimeout(() => {
          if (!document.hidden) refresh({ quiet: true, background: true });
        }, [2000, 8000][retries++]);
      }
      if (!state) showConnectionError(error.status !== 401 && error.status !== 403);
      else {
        state.readFailed = true;
        document.dispatchEvent(new CustomEvent('eden-state', { detail: state }));
        if (current === 'metrics' || current === 'infrastructure') await render();
        if (!options.quiet) toast(error.message || 'Unable to refresh observations.', 'error');
      }
    }
  }
  function setTheme(theme) {
    document.documentElement.dataset.theme = theme;
    try {
      localStorage.setItem('eden-theme', theme);
    } catch {}
    $('#theme-toggle').innerHTML = icon(theme === 'dark' ? 'sun' : 'moon');
    $('#theme-toggle').setAttribute('aria-label', `Switch to ${theme === 'dark' ? 'light' : 'dark'} theme`);
    $('meta[name="theme-color"]').content = theme === 'dark' ? '#111a17' : '#f6f7f3';
  }
  function initPalette() {
    const dialog = $('#command-dialog'),
      input = $('#command-search'),
      list = $('#command-results');
    let selected = 0,
      filtered = [];
    input.setAttribute('aria-expanded', 'false');
    const commands = [
      ...Object.entries(names).map(([id, label]) => ({
        id,
        label,
        symbol: id === 'metrics' ? 'cpu' : id,
        detail: 'Workspace',
        run: () => window.Eden.navigate(id),
      })),
      {
        id: 'refresh',
        label: 'Refresh workspace observations',
        symbol: 'refresh',
        detail: 'Action',
        run: () => refresh(),
      },
      {
        id: 'theme',
        label: 'Switch color theme',
        symbol: 'moon',
        detail: 'Appearance',
        run: () => $('#theme-toggle').click(),
      },
    ];
    function draw() {
      const term = input.value.trim().toLowerCase();
      filtered = commands.filter((command) =>
        [command.label, command.id, command.id === 'metrics' ? 'resources' : '']
          .some((value) => value.toLowerCase().includes(term)),
      );
      selected = Math.min(selected, Math.max(0, filtered.length - 1));
      const boundary = filtered.findIndex((command) => command.detail !== 'Workspace');
      dialog.querySelector('.command-label').textContent = !filtered.length
        ? 'No matching commands'
        : boundary === 0 ? 'Actions' : 'Workspaces';
      list.innerHTML = filtered.length
        ? filtered
            .map(
              (command, index) =>
                (index > 0 && index === boundary ? '<div class="command-label" role="presentation">Actions</div>' : '') +
                `<button type="button" class="command-option" tabindex="-1" role="option" id="cmd-${command.id}" data-command="${index}" aria-selected="${index === selected}">${icon(command.symbol)}<span>${esc(command.label)}</span><small>${command.id === current ? 'Current' : command.detail === 'Workspace' ? '' : command.detail}</small></button>`,
            )
            .join('')
        : '<p class="command-empty" role="presentation">Try a workspace name or an action.</p>';
      if (filtered[selected]) input.setAttribute('aria-activedescendant', `cmd-${filtered[selected].id}`);
      else input.removeAttribute('aria-activedescendant');
    }
    list.addEventListener('click', (event) => {
      const option = event.target.closest('[data-command]');
      if (option) execute(Number(option.dataset.command));
    });
    function selectCommand(index, scroll = false) {
      const option = list.querySelector(`[data-command="${index}"]`);
      if (!option) return;
      selected = index;
      $('[aria-selected=true]', list)?.setAttribute('aria-selected', 'false');
      option.setAttribute('aria-selected', 'true');
      input.setAttribute('aria-activedescendant', option.id);
      if (scroll) option.scrollIntoView({ block: 'nearest' });
    }
    list.addEventListener('pointermove', (event) => {
      if (event.pointerType === 'touch') return;
      const option = event.target.closest('[data-command]');
      if (option && Number(option.dataset.command) !== selected)
        selectCommand(Number(option.dataset.command));
    });
    dialog.addEventListener('close', () => {
      // A reopened palette can receive a close event from its previous opening.
      if (dialog.open) return;
      input.setAttribute('aria-expanded', 'false');
      input.removeAttribute('aria-activedescendant');
    });
    function execute(index) {
      if (!filtered[index]) return;
      dialog.close();
      filtered[index].run();
    }
    function open() {
      if ($('dialog[open]') || document.body.classList.contains('auth-failed')) return;
      dialog.showModal();
      input.setAttribute('aria-expanded', 'true');
      input.value = '';
      list.scrollTop = 0;
      selected = 0;
      draw();
      input.focus();
    }
    $('#command-trigger').addEventListener('click', open);
    document.addEventListener('keydown', (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        dialog.open ? dialog.close() : open();
      }
    });
    input.addEventListener('input', () => {
      selected = 0;
      draw();
      list.scrollTop = 0;
    });
    input.addEventListener('keydown', (event) => {
      if (event.isComposing) return;
      if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
        // Home and End edit a query. With an empty query they navigate commands.
        if (input.value && ['Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const index = event.key === 'Home' ? 0 : event.key === 'End' ? filtered.length - 1
          : (selected + (event.key === 'ArrowDown' ? 1 : -1) + filtered.length) % Math.max(filtered.length, 1);
        selectCommand(index, true);
      }
      if (event.key === 'Enter') {
        event.preventDefault();
        execute(selected);
      }
    });
    dialog.addEventListener('click', (event) => {
      if (event.target === dialog) {
        const rect = dialog.getBoundingClientRect();
        if (
          event.clientX < rect.left ||
          event.clientX > rect.right ||
          event.clientY < rect.top ||
          event.clientY > rect.bottom
        )
          dialog.close();
      }
    });
  }
  pages.set('metrics', { render: overview });
  pages.set('infrastructure', { render: infrastructure });
  hydrateIcons();
  let theme = 'light';
  try {
    theme = localStorage.getItem('eden-theme') || 'light';
  } catch {}
  setTheme(theme === 'dark' ? 'dark' : 'light');
  $('#theme-toggle').addEventListener('click', () =>
    setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'),
  );
  window.addEventListener('hashchange', () => render());
  window.addEventListener('eden-ready', () => refresh({ quiet: true }));
  function showConnectionError(canRetry) {
    document.body.classList.add('auth-failed');
    $('#environment').inert = true;
    $('.main-shell').inert = false;
    const title = canRetry ? 'Connection unavailable' : 'Session unavailable';
    const message = canRetry
      ? 'Eden could not read the local workspace. Check that the local console is running, then retry.'
      : 'Restart the local console with python3 -m console.server --open and use the new launch link.';
    $('#page-view').innerHTML = `<section class="connection-state" role="alert">
      ${icon(canRetry ? 'refresh' : 'lock')}
      <h1>${title}</h1><p>${message}</p>
      ${canRetry ? '<button class="btn primary" type="button">Retry connection</button>' : ''}
    </section>`;
    const retry = $('.connection-state button');
    if (retry) retry.onclick = () => {
      retry.disabled = true;
      clearTimeout(retryTimer);
      refresh({ quiet: true });
    };
  }
  window.addEventListener('eden-auth-error', () => {
    if (!state) showConnectionError(false);
  });
  // iOS shrinks the visual viewport for the keyboard while fixed dialogs
  // still use the full layout viewport. Leave pinch zoom to the browser.
  function trackKeyboard() {
    const viewport = window.visualViewport;
    if (!viewport) return;
    const root = document.documentElement;
    let pending = 0;
    function fit() {
      pending = 0;
      const reduced = viewport.scale === 1 && innerHeight - viewport.height > 80;
      root.toggleAttribute('data-keyboard', reduced);
      if (!reduced) {
        root.style.removeProperty('--visible-top');
        root.style.removeProperty('--visible-height');
        return;
      }
      root.style.setProperty('--visible-top', Math.round(viewport.offsetTop) + 'px');
      root.style.setProperty('--visible-height', Math.floor(viewport.height) + 'px');
      const field = document.activeElement;
      if (!field?.matches('input, textarea, select')) return;
      const rect = field.getBoundingClientRect();
      const pane = field.closest('.mc-dialog-body, #server-setup, #inspector, .main-shell');
      if (!pane) return;
      const bounds = pane.getBoundingClientRect();
      const top = Math.max(bounds.top, viewport.offsetTop) + (pane.querySelector(':scope > header, :scope > .inspect-title')?.offsetHeight || 0);
      const bottom = Math.min(bounds.bottom, viewport.offsetTop + viewport.height) -
        (pane.id === 'server-setup' ? pane.querySelector('footer')?.offsetHeight || 0 : 0);
      if (rect.top < top || rect.bottom > bottom)
        pane.scrollTop += rect.top - top - Math.max(0, (bottom - top - rect.height) / 2);
    }
    function schedule() {
      if (!pending) pending = requestAnimationFrame(fit);
    }
    // Safari can finish panning the page after the last viewport resize.
    // Read the settled offset once, without continually recentering the field.
    let settled;
    function resize() {
      schedule();
      clearTimeout(settled);
      if (document.activeElement?.matches('input, textarea, select')) {
        settled = setTimeout(schedule, 450);
      }
    }
    viewport.addEventListener('resize', resize);
    viewport.addEventListener('scroll', schedule);
    window.addEventListener('scroll', schedule);
    document.addEventListener('focusin', resize);
    schedule();
  }
  trackKeyboard();
  initToolNavigation();
  initPalette();
  if (window.edenApi?.ready) refresh({ quiet: true });
  setInterval(() => {
    if (!document.hidden) refresh({ quiet: true, background: true });
  }, 30000);
})();
