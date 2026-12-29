// The SVG is a second projection of the same host/workload identities as WebGL.
import { stationArt } from './atlas-art.js';
import { gestures } from './gestures.js';
import { arrange, boxKey } from './topology.js';

const clamp = (n, min, max) => Math.max(min, Math.min(max, n));
const e = (value) => window.Eden.escape(value);
const target = (item) => item?.closest?.('[data-station],[data-box]');
const identity = (item) => item?.dataset.box || item?.dataset.station || '';
const healthColor = (health) =>
  health === 'healthy' ? '#9df4bb' : health === 'unhealthy' ? '#ffb261' : '#d0e2d9';
const at = (event) => target(document.elementFromPoint(event.clientX, event.clientY));
const motion = matchMedia('(prefers-reduced-motion: reduce)');
// Each use inherits its island's light state. Even a dense island needs
// just one style change, and the health dot remains individually readable.
const fixtures = `<defs><g id="atlas-beacon" pointer-events="none">
  <rect x="-7" y="-2.8" width="14" height="5.6" rx="2.3" fill="#133b39" stroke="#f6ddb1" stroke-width=".55"/>
  <circle cx="-4.2" r="1.65" fill="var(--outer-lens)"/>
  <circle r="1.65" fill="var(--center-lens)"/>
  <circle cx="4.2" r="1.65" fill="var(--outer-lens)"/>
  </g></defs>`;

function trace(p, c, id, portrait) {
  const u = Math.sign(p.x - c.x),
    v = Math.sign(p.y - c.y);
  const x = c.x + (p.x - c.x) * 0.51,
    y = c.y + (p.y - c.y) * 0.55;
  const r = Math.min(24, Math.abs(p.x - c.x) * 0.17, Math.abs(p.y - c.y) * 0.2);
  const horizontal = portrait ? Math.abs(p.x - c.x) > Math.abs(p.y - c.y) * 2 : Math.abs(p.x - c.x) > 40;
  const path = horizontal
    ? `M${c.x} ${c.y} H${x - u * r} q${u * r} 0 ${u * r} ${v * r} V${p.y - v * r} q0 ${v * r} ${u * r} ${v * r} H${p.x}`
    : `M${c.x} ${c.y} V${y - v * r} q0 ${v * r} ${u * r} ${v * r} H${p.x - u * r} q${u * r} 0 ${u * r} ${v * r} V${p.y}`;
  return `<g class="atlas-trace" data-branch="${e(id)}" fill="none">
    <path d="${path}" stroke="var(--trace)" stroke-width="7"/>
    <path d="${path}" stroke="var(--porcelain)" stroke-width="4.6"/>
    <path d="${path}" stroke="var(--current)" stroke-width="2.6" stroke-linecap="round" stroke-dasharray="10 110" class="atlas-flow"/></g>`;
}

function symbol(node, p, compact) {
  const { id, kind, label, host, color } = node,
    { x, y, r } = p;
  const hero = kind === 'eden',
    width = r * (hero ? 1.64 : 1.55),
    count = hero ? 60 : 24;
  const ticks = Array.from(
    { length: count },
    (_, i) => `<path transform="rotate(${(i * 360) / count})" d="M0 -${r + 5} v${i % 5 === 0 ? 6 : 3}"/>`,
  ).join('');
  const short = label.length > (compact ? 15 : 23) ? label.slice(0, compact ? 14 : 22) + '…' : label;
  return `<g data-station="${e(id)}" data-host="${e(host?.id)}" tabindex="0" role="button" aria-label="${e(label)}" transform="translate(${x} ${y})">
    <g class="atlas-squash">
    <circle r="${r + 8}" fill="transparent"/>
    ${host ? `<circle class="guard-orbit" r="${r + 9}" fill="none" stroke-width="3.5" pointer-events="none"/>` : ''}
    <circle r="${r}" cy="3" fill="var(--trace)" opacity=".32"/>
    <circle class="atlas-disc" r="${r}" fill="var(--disc)" stroke="${color || 'var(--trace)'}" stroke-width="${host ? 2.8 : 1.5}"/>
    <g stroke="var(--trace)" stroke-width="1.1" opacity=".8" class="${hero ? 'atlas-dial' : ''}">${ticks}</g>
    <circle class="atlas-rim" r="${r - 6}" fill="none" stroke="var(--trace)" stroke-width="1" opacity=".6"/>
    ${
      compact && node.rows?.length
        ? `<path d="M-19 -${r - 16}h38" stroke="${color}" stroke-width="4" stroke-linecap="round"/>`
        : `<g transform="scale(${width / 144}) translate(-72 -58)">${stationArt(kind)}</g>`
    }
    ${host ? `<use href="#atlas-beacon" class="guard-bank guard-master" transform="translate(0 -${r * (compact && node.rows.length ? 0.81 : 0.52)}) scale(${r / 31})"/>` : ''}
    </g>
    <text class="atlas-label" text-anchor="middle" y="${r + 28}">${e(short)}</text>
  </g>`;
}

function pods(island, center, nodes, compact, portrait) {
  const rows = island.rows;
  if (!rows.length) return '';
  const tray = compact ? center.r * 1.35 : portrait ? 57 : 102,
    h = compact ? center.r * 1.24 : portrait ? 96 : 144;
  const cols = Math.ceil(Math.sqrt((rows.length * tray) / h)),
    n = Math.ceil(rows.length / cols);
  const w = Math.min(tray / cols, h / n, compact ? 65 : portrait ? 25 : 38);
  const start = compact ? center.x - (w * cols) / 2 : center.x + center.r + (portrait ? 13 : 25);
  let html = compact
    ? ''
    : `<path class="atlas-trace" fill="none" stroke="var(--trace)" stroke-width="1.6"
     d="M${center.x + center.r} ${center.y} H${start - 4} m0 ${-w * n * 0.5} v${w * n}"/>`;
  for (const [i, row] of rows.entries()) {
    const last = compact && Math.floor(i / cols) === n - 1 ? (n * cols - rows.length) * 0.5 : 0;
    const px = start + ((i % cols) + 0.5 + last) * w,
      py = center.y + (Math.floor(i / cols) - (n - 1) * 0.5) * w;
    const key = boxKey(island.host, row);
    nodes.set(key, { x: px, y: py, r: w * 0.5 });
    html += `<g transform="translate(${px} ${py}) scale(${w / 26})" tabindex="${i === 0 ? 0 : -1}" role="button"
       data-host="${e(island.host.id)}" data-box="${e(key)}" aria-label="${e(island.label + ' · ' + row.label)}" aria-describedby="guard-scope-${island.index}">
      <g class="atlas-squash">
      <rect x="-13" y="-13" width="26" height="26" fill="transparent"/>
      <rect class="atlas-pod" x="-10" y="-10" width="20" height="20" rx="${row.kind === 'service' ? 10 : 5}"/>
      <path d="${row.kind === 'service' ? 'M-6 -4l4 4-4 4M0 4h2' : 'M-5 -4h10M-5 0h10M-5 4h4'}" stroke="var(--porcelain)" stroke-width="1.6" stroke-linecap="round" fill="none"/>
      <circle class="atlas-health" cx="5" cy="4" r="1.6" fill="${healthColor(row.health)}"/>
      <use href="#atlas-beacon" class="guard-bank" y="-9.5"/>
      </g></g>`;
  }
  return html;
}

export function createAtlas({ svg, hover, select }) {
  let map,
    network,
    width,
    height,
    scale,
    cx,
    cy,
    baseX,
    baseY,
    portrait,
    signature = '',
    picked = '',
    level = 1,
    tx = 0,
    ty = 0;
  let layer,
    focusId = '',
    raf = 0,
    compact,
    routeKey = '';
  const nodes = new Map(),
    art = new Map(),
    health = new Map();
  function draw() {
    const html = [fixtures];
    const c = nodes.get('eden');
    for (const id of map.nodes.keys()) if (id !== 'eden') html.push(trace(nodes.get(id), c, id, portrait));
    html.push('<g class="atlas-bridges" pointer-events="none"></g>');
    for (const node of map.nodes.values()) {
      const p = nodes.get(node.id);
      if (node.host)
        html.push(`<g data-island="${e(node.host.id)}"><desc id="guard-scope-${node.index}"></desc>`);
      html.push(symbol(node, p, compact));
      if (node.rows) html.push(pods(node, p, nodes, compact, portrait));
      if (node.host) html.push('</g>');
    }
    html.push('<g class="atlas-wiring" pointer-events="none"></g>');
    const focused = identity(target(document.activeElement));
    svg.innerHTML = '<g class="atlas-stage">' + html.join('') + '</g>';
    layer = svg.firstElementChild;
    art.clear();
    svg.querySelectorAll('[data-station],[data-box]').forEach((node) => art.set(identity(node), node));
    health.clear();
    for (const [id, { row }] of map.workloads) health.set(id, healthColor(row.health));
    if (focused) art.get(focused)?.focus({ preventScroll: true });
    routeKey = '';
    threats(alarms);
    highlight();
  }
  // A health change does not affect geometry, focus, routes or host alarms.
  function updateHealth() {
    for (const [id, { row }] of map.workloads) {
      const color = healthColor(row.health);
      if (health.get(id) === color) continue;
      art.get(id).querySelector('.atlas-health').setAttribute('fill', color);
      health.set(id, color);
    }
  }
  function linkMap(value) {
    network = value;
    if (!layer) return;
    const edges = value?.routes(picked) || [];
    const key = JSON.stringify([picked, edges, [...(value?.coverage || [])]]);
    if (routeKey === key) return;
    routeKey = key;
    for (const group of layer.querySelectorAll('[data-branch]')) {
      const status = value?.coverage.get(group.dataset.branch);
      group.classList.toggle('observed', status === 'observed' || status === 'partial');
    }
    const bridges = [],
      wires = [];
    for (const node of art.values()) node.classList.remove('peer');
    for (const edge of edges) {
      const a = nodes.get(edge.a),
        b = nodes.get(edge.b);
      if (!a || !b) continue;
      const dx = b.x - a.x,
        dy = b.y - a.y;
      const wiresOnly = map.workloads.has(edge.a) || map.workloads.has(edge.b);
      const curve = wiresOnly ? 0.2 : Math.abs(dy) > Math.abs(dx) ? Math.sign(dy) * 0.58 : 0.22;
      const path = `M${a.x} ${a.y} Q${(a.x + b.x) * 0.5 + dy * curve} ${(a.y + b.y) * 0.5 - dx * curve} ${b.x} ${b.y}`;
      const size = wiresOnly ? Math.min(a.r, b.r) * 0.15 : 5;
      if (picked === edge.a || picked === edge.b)
        art.get(picked === edge.a ? edge.b : edge.a)?.classList.add('peer');
      (wiresOnly ? wires : bridges).push(`<g data-link="${edge.kind}" fill="none" stroke-linecap="round">
        <path d="${path}" stroke="${edge.kind === 'tcp' ? '#008abe' : '#d18b30'}" stroke-width="${size}" opacity=".87"/>
        ${edge.kind === 'tcp' ? `<path d="${path}" stroke="#c6fffe" stroke-width="${size * 0.45}" stroke-dasharray="6 42" class="atlas-stream"/>` : ''}</g>`);
    }
    layer.querySelector('.atlas-bridges').innerHTML = bridges.join('');
    layer.querySelector('.atlas-wiring').innerHTML = wires.join('');
    svg.dataset.routes = edges.length;
  }
  function frame() {
    level = clamp(level, 0.55, Math.max(14, 6 / scale));
    tx = clamp(tx, -width * 0.88 * level, width * 0.88 * level);
    ty = clamp(ty, -height * 0.88 * level, height * 0.88 * level);
    layer.setAttribute(
      'transform',
      `translate(${baseX + tx} ${baseY + ty}) scale(${scale * level}) translate(${-cx} ${-cy})`,
    );
    svg.dataset.zoom = level.toFixed(3);
    svg.style.setProperty(
      '--caption-size',
      clamp((portrait ? 13 : 15) * scale, 10.5, 17) / (scale * level) + 'px',
    );
    svg.classList.toggle('atlas-enlarged', scale * level > 2.65);
    svg.classList.toggle('atlas-tiny', scale * level < 0.37);
  }
  let alarms = new Map();
  function threats(next) {
    alarms = next;
    for (const island of map.islands) {
      const item = art.get(island.id);
      if (!item || !island.host) continue;
      const signal = alarms.get(island.host.id);
      const group = item.parentNode;
      if (item.dataset.risk === signal?.level && group.hasAttribute('data-preview') === !!signal?.preview)
        continue;
      if (signal) item.dataset.risk = signal.level;
      else delete item.dataset.risk;
      if (signal) group.dataset.signal = signal.level;
      else delete group.dataset.signal;
      group.toggleAttribute('data-preview', !!signal?.preview);
      const note = signal ? (signal.preview ? 'Light test · ' : 'Host threat level · ') + signal.level : '';
      group.querySelector('desc').textContent = note;
      item.setAttribute('aria-label', note ? island.label + ' · ' + note : island.label);
    }
  }
  function highlight() {
    for (const [id, item] of art) item.classList.toggle('picked', id === picked);
    linkMap(network);
  }
  function stop() {
    if (raf) cancelAnimationFrame(raf);
    raf = 0;
    svg.dataset.flying = 'false';
  }
  function fly(z, x, y, instant) {
    stop();
    const jump = () => {
      tx = x;
      ty = y;
      level = z;
      frame();
    };
    if (instant || motion.matches || svg.closest('.motion-off') || svg.closest('[data-view="3d"]')) {
      jump();
      return;
    }
    const start = performance.now(),
      from = level;
    const left = tx / level,
      top = ty / level,
      dx = x / z - left,
      dy = y / z - top;
    const distance = Math.hypot(dx, dy),
      via = Math.min(z, from, width / Math.max(1, distance * 1.3));
    const duration = clamp(330 + distance * 0.21, 340, 620);
    svg.dataset.flying = 'true';
    function move(now) {
      const u = clamp((now - start) / duration, 0, 1),
        t = u * u * (3 - 2 * u),
        m = 1 - t;
      level = Math.exp(m * m * Math.log(from) + 2 * m * t * Math.log(via) + t * t * Math.log(z));
      tx = (left + t * dx) * level;
      ty = (top + t * dy) * level;
      frame();
      if (u < 1) raf = requestAnimationFrame(move);
      else {
        stop();
        jump();
      }
    }
    raf = requestAnimationFrame(move);
  }
  function aim(instant = false) {
    const p = nodes.get(picked);
    if (!p) {
      fly(1, 0, 0, instant);
      return;
    }
    const mobile = width <= 640;
    const w = mobile ? width : Math.max(width - 350, width * 0.48),
      h = mobile ? height * 0.46 : height - 145;
    const tray = !compact && map.nodes.get(picked)?.rows?.length ? (portrait ? 70 : 127) : 0;
    const span = Math.max(50, p.r * 3.4);
    const z = clamp(
      Math.min(h / span, w / Math.max(span, 2 * p.r + tray + 26)) / scale,
      1,
      Math.max(9, 5 / scale),
    );
    fly(
      z,
      w * 0.5 - baseX - (p.x + tray * 0.5 - cx) * scale * z,
      (mobile ? height * 0.33 : height * 0.5) - baseY - (p.y - cy) * scale * z,
      instant,
    );
  }
  function layout() {
    const w = svg.clientWidth,
      h = svg.clientHeight;
    if (!w || !h || !map) return;
    const resize = w !== width || h !== height;
    width = w;
    height = h;
    const mobile = w <= 640,
      short = h <= 550;
    const top = short ? 60 : mobile ? 104 : 92,
      bottom = short ? 58 : mobile ? 145 : 95;
    const roomW = w - (mobile ? 16 : w <= 850 ? 91 : 134),
      roomH = Math.max(140, h - top - bottom);
    portrait = roomW / roomH < 1.17;
    compact = map.islands.length > 1;
    const plan = arrange(map, portrait);
    cx = compact ? 0 : portrait ? 205 : 510;
    cy = compact ? 0 : portrait ? 299 : 285;
    scale = Math.min(
      roomW / (compact ? plan.w * 51 : cx * 2),
      roomH / (compact ? plan.h * 55 : cy * 2),
      1.85,
    );
    baseX = width * 0.5 - (mobile ? 0 : 18);
    baseY = top + roomH * 0.5;
    const next = JSON.stringify([
      portrait,
      map.signature,
      ...map.islands.map((s) => [s.label, s.rows.map((row) => [row.id, row.label, row.kind])]),
    ]);
    const redraw = signature !== next;
    const old = nodes.get(picked);
    if (redraw) {
      signature = next;
      nodes.clear();
      if (compact) {
        for (const [id, pt] of plan.points) {
          const r = id === 'eden' ? 115 : map.nodes.get(id).kind === 'fleet' ? 96 : 85;
          nodes.set(id, { x: pt.x * 51, y: pt.y * 55 - 9, r: r * pt.scale });
        }
      } else {
        const ids = ['eden', 'projects', 'worker', map.islands[0].id, 'evidence'];
        const dims = portrait
          ? [
              [205, 282, 81],
              [81, 78, 59],
              [81, 489, 59],
              [276, 78, 57],
              [329, 489, 59],
            ]
          : [
              [500, 266, 126],
              [172, 113, 89],
              [172, 436, 89],
              [789, 113, 89],
              [816, 436, 89],
            ];
        ids.forEach((id, i) => nodes.set(id, { x: dims[i][0], y: dims[i][1], r: dims[i][2] }));
      }
      draw();
    } else updateHealth();
    if (resize || (redraw && picked && JSON.stringify(old) !== JSON.stringify(nodes.get(picked)))) aim(true);
    else frame();
  }
  function anchors() {
    const positions = {};
    for (const id of map.nodes.keys()) {
      const p = nodes.get(id);
      if (p)
        positions[id] = {
          x: baseX + tx + (p.x - cx) * scale * level,
          y: baseY + ty + (p.y - cy) * scale * level,
          width: p.r * 2 * scale * level,
        };
    }
    return positions;
  }
  function focus(id) {
    if (focusId && id === '') art.get(focusId)?.focus({ preventScroll: true });
    focusId = '';
    picked = id;
    highlight();
    aim();
  }
  function zoom(factor, x = width * 0.5, y = height * 0.5) {
    stop();
    const ratio = clamp(level * factor, 0.55, Math.max(14, 6 / scale)) / level;
    tx += (x - baseX - tx) * (1 - ratio);
    ty += (y - baseY - ty) * (1 - ratio);
    level *= ratio;
    frame();
  }
  function pan(dx, dy) {
    stop();
    tx += dx;
    ty += dy;
    frame();
  }
  const cancel = gestures(svg, {
    pan,
    zoom,
    start: stop,
    tap: (event) => select(identity(at(event))),
    hover: (event) => (event ? hover(identity(at(event)), event.clientX, event.clientY) : hover('')),
    reset: () => select(''),
  });
  svg.addEventListener('keydown', (event) => {
    const item = target(event.target);
    if (item?.dataset.box && ['ArrowLeft', 'ArrowUp', 'ArrowRight', 'ArrowDown', 'Home', 'End'].includes(event.key)) {
      event.preventDefault();
      event.stopPropagation();
      const group = [...svg.querySelectorAll('[data-box]')].filter(el => el.dataset.host === item.dataset.host);
      const step = ['ArrowLeft', 'ArrowUp'].includes(event.key) ? -1 : 1;
      const index = event.key === 'Home' ? 0 : event.key === 'End' ? group.length - 1 :
        (group.indexOf(item) + step + group.length) % group.length;
      for (const el of group) el.setAttribute('tabindex', el === group[index] ? '0' : '-1');
      group[index].focus({ preventScroll: true });
      return;
    }
    if (item && ['Enter', ' '].includes(event.key)) {
      event.preventDefault();
      select(identity(item));
      focusId = identity(item);
    }
  });
  svg.addEventListener('focusin', (event) => {
    const item = target(event.target);
    if (item && item.matches(':focus-visible')) {
      const r = item.getBoundingClientRect();
      hover(identity(item), r.left + r.width * 0.5, r.top);
    }
  });
  svg.addEventListener('focusout', () => hover(''));
  new ResizeObserver(layout).observe(svg);
  return {
    focus,
    threats,
    pan,
    zoom,
    cancel,
    linkMap,
    anchors,
    reset: () => focus(''),
    update(next) {
      map = next;
      layout();
    },
  };
}
