// Stable scene identities never depend on which machine has the operator's focus.
export const hostKey = (host) => 'host:' + host.id;
export const boxKey = (host, row) => 'box:' + host.id + ':' + row.id;
export const palette = ['#2dac8d', '#4286b7', '#c28042', '#8a78bf', '#609844', '#c36d76', '#508d94'];
const tools = [
  ['eden', 'Eden Control', 4.14, 3.8, 0.54],
  ['projects', 'Repositories', 3.33, 2.85, 0.5],
  ['worker', 'Workstation', 3.85, 3.05, 0.25],
  ['evidence', 'Evidence vault', 3.15, 2.83, 0.2],
];
export function topology(state) {
  const hosts = Array.isArray(state.hosts) ? state.hosts : state.host?.id ? [state.host] : [];
  const nodes = new Map(),
    islands = [],
    workloads = new Map(),
    instances = new Map();
  for (const [id, label, w, d, y] of tools) nodes.set(id, { id, label, w, d, y, kind: id });
  for (const h of hosts) {
    if (!h.id || nodes.has(hostKey(h))) continue;
    const id = hostKey(h),
      index = islands.length;
    const island = {
      id,
      host: h,
      label: h.hostname || h.id,
      w: 4.04,
      d: 3.28,
      y: 0.46,
      kind: 'fleet',
      rows: [],
      index,
      color: palette[index % palette.length],
    };
    islands.push(island);
    nodes.set(id, island);
    const table = new Map();
    for (const row of h.fleet?.containers || []) {
      if (!row.id) continue;
      const key = boxKey(h, row);
      if (workloads.has(key)) continue;
      workloads.set(key, { id: key, label: row.label || row.id, host: h, row, island });
      island.rows.push(row);
      if (row.instance) table.set(row.instance, table.has(row.instance) ? null : key);
    }
    instances.set(h.id, table);
    island.rows.sort(
      (a, b) => String(a.project || '').localeCompare(String(b.project || '')) || a.id.localeCompare(b.id),
    );
  }
  if (!islands.length) {
    const waiting = {
      id: 'fleet',
      kind: 'fleet',
      label: 'Add a server',
      w: 4.04,
      d: 3.28,
      y: 0.46,
      rows: [],
      color: palette[0],
      index: 0,
    };
    islands.push(waiting);
    nodes.set(waiting.id, waiting);
  }
  const station = (id) => workloads.get(id)?.island || nodes.get(id);
  const resolve = (end) => {
    const station = nodes.get('host:' + end?.host);
    if (!station?.host || station.host.source === 'offline') return null;
    return end.instance ? instances.get(end.host)?.get(end.instance) : station.id;
  };
  return { nodes, workloads, islands, station, resolve, hosts, signature: JSON.stringify([...nodes.keys()]) };
}

// Layout is expressed in a plane parallel to the default camera. Each mode maps
// those coordinates into its own units, preserving neighbourhoods at the fold.
export function arrange(map, portrait) {
  const n = map.islands.length;
  const points = new Map();
  const put = (id, x, y, scale = 1) => points.set(id, { x, y, scale });
  if (n === 1) {
    const a = portrait ? 2.46 : 4.77,
      b = portrait ? 4.35 : 1.35;
    put('eden', 0, 0);
    put('projects', -a, -b);
    put('worker', portrait ? -a : -4.42, portrait ? 3.84 : 1.68);
    put(map.islands[0].id, portrait ? a : 4.72, portrait ? -b : -1.23);
    put('evidence', portrait ? a : 4.42, portrait ? 3.84 : 1.75);
    return { points, w: portrait ? 10.47 : 17.25, h: portrait ? 16.75 : 11.38 };
  }
  if (portrait) {
    const cols = n > 12 ? 4 : n > 5 ? 3 : 2,
      rows = Math.ceil(n / cols);
    const pitch = 5.55,
      step = 5.25,
      top = -(rows + 1) * step * 0.5;
    for (const [i, id] of ['projects', 'worker', 'evidence'].entries())
      put(id, (i - 1) * Math.max(3.95, (cols - 1) * 2.1), top, 0.77);
    put('eden', 0, top + step + 0.35);
    map.islands.forEach((s, i) => {
      const row = Math.floor(i / cols),
        count = Math.min(n - row * cols, cols);
      put(s.id, ((i % cols) - (count - 1) * 0.5) * pitch, top + (row + 2) * step);
    });
    return { points, w: Math.max(12.4, cols * pitch + 0.9), h: step * (rows + 1) + 5.6 };
  }
  const cols = n <= 3 ? 1 : Math.ceil(n / (n > 12 ? 4 : 3)),
    rows = Math.ceil(n / cols);
  const step = 5.95,
    offset = (cols - 1) * step * 0.5,
    depth = 4.85;
  put('eden', -offset, 0);
  for (const [i, id] of ['projects', 'worker', 'evidence'].entries())
    put(id, -offset - step + (i === 1 ? -0.3 : 0.45), (i - 1) * 4.06, 0.81);
  map.islands.forEach((s, i) => {
    const col = i % cols,
      count = Math.floor((n - 1 - col) / cols) + 1;
    put(
      s.id,
      (col + 1) * step - offset + (Math.floor(i / cols) % 2 ? 0.18 : -0.18),
      (Math.floor(i / cols) - (count - 1) * 0.5) * depth,
    );
  });
  return { points, w: step * (cols + 1) + 6.55, h: Math.max(13.45, depth * (rows - 1) + 5.8) };
}

export function connections(map, report, now = Date.now() / 1000) {
  const observed =
    report?.schema === 'eden.connections/v1' &&
    report.state === 'sampled' &&
    report.at > 0 &&
    now - report.at < Math.min(45, report.ttl) &&
    now >= report.at - 5;
  const coverage = new Map(),
    pairs = [],
    memberships = [];
  if (observed) {
    for (const item of report.coverage || []) {
      const island = map.resolve({ host: item.host });
      if (island) coverage.set(island, item.state);
    }
    for (const item of report.links || []) {
      const a = map.resolve(item.a),
        b = map.resolve(item.b);
      if (
        !a ||
        !b ||
        a === b ||
        !(item.count > 0) ||
        ![a, b].every((id) => ['partial', 'observed'].includes(coverage.get(map.station(id)?.id)))
      )
        continue;
      pairs.push({ a, b, count: item.count, kind: 'tcp' });
    }
    for (const item of report.networks || []) {
      const group = item.instances
        .map((instance) => map.resolve({ host: item.host, instance }))
        .filter(Boolean);
      if (group.length > 1 && ['partial', 'observed'].includes(coverage.get('host:' + item.host)))
        memberships.push(group);
    }
  }
  function peers(id) {
    const list = new Map();
    for (const pair of pairs) {
      const other = id === pair.a ? pair.b : id === pair.b ? pair.a : null;
      if (other) list.set(other, pair.count);
    }
    for (const group of memberships)
      if (group.includes(id))
        for (const other of group) {
          if (other !== id && !list.has(other)) list.set(other, 0);
        }
    return list;
  }
  function serverPeers(id) {
    const list = new Map();
    for (const pair of pairs) {
      const a = map.station(pair.a).id,
        b = map.station(pair.b).id;
      if (a === b || (a !== id && b !== id)) continue;
      const other = a === id ? b : a;
      list.set(other, (list.get(other) || 0) + pair.count);
    }
    return list;
  }
  function routes(id) {
    if (map.workloads.has(id))
      return [...peers(id)].map(([b, count]) => ({ a: id, b, count, kind: count ? 'tcp' : 'network' }));
    const links = [];
    for (const s of map.islands) {
      for (const [b, count] of serverPeers(s.id))
        if (s.id < b) links.push({ a: s.id, b, count, kind: 'tcp' });
    }
    for (const pair of pairs) {
      if (map.station(pair.a).id === id && map.station(pair.b).id === id) links.push(pair);
    }
    return links;
  }
  return {
    observed,
    coverage,
    pairs,
    memberships,
    routes,
    peers,
    serverPeers,
    at: observed ? report.at : 0,
    truncated: observed && report.truncated,
    state: observed ? 'sampled' : report?.state === 'sampled' ? 'expired' : report?.state || 'pending',
  };
}
