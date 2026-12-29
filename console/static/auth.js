// Exchange the one-use URL fragment for a private same-origin session.
(async () => {
  const fragment = new URLSearchParams(location.hash.slice(1));
  const token = fragment.get('token');
  if (token) history.replaceState(null, '', location.pathname + location.search);
  /**
   * @typedef {'missions'|'projects'|'settings'|'worker'} Tool
   * @typedef {{authenticated_actor: string, control?: object, catalog?: object}} Workspace
   * @typedef {{project: string, status: string, q: string, offset: number}} MemoryQuery
   * @typedef {{items: object[], total: number, offset: number, limit: number}} MemoryPage
   * @typedef {{action: string, actor: string, [key: string]: unknown}} OperatorCommand
   * @typedef {{ok: boolean, status: string, result?: object, error?: string}} ActionResult
   */
  function readSignal(signal) {
    const timeout = AbortSignal.timeout(15000);
    return signal && AbortSignal.any ? AbortSignal.any([signal, timeout]) : signal || timeout;
  }
  /** @param {Tool} page @param {AbortSignal} [signal] @returns {Promise<Workspace>} */
  async function tool(page, signal) {
    const data = await request('/api/tool?' + encodeURIComponent(page), { signal: readSignal(signal) });
    if (typeof data?.authenticated_actor !== 'string') throw Error('Invalid workspace response');
    return data;
  }
  /** @param {MemoryQuery} params @param {AbortSignal} signal @returns {Promise<MemoryPage>} */
  async function memory(params, signal) {
    const query = new URLSearchParams({ ...params, offset: String(params.offset) });
    const data = await request('/api/projects/memory?' + query, { signal });
    if (!Array.isArray(data?.items) || !Number.isSafeInteger(data.total) || data.total < data.items.length)
      throw Error('Invalid project memory response');
    return data;
  }
  async function request(path, options = {}) {
    // Bound the entire read, including the body. Operations with side effects
    // and monitoring reads with their own cancellation keep their own policy.
    if (!options.method && !options.signal) {
      options.signal = AbortSignal.timeout(path === '/api/connections' ? 4500 : 15000);
    }
    const response = await fetch(path, { credentials: 'same-origin', cache: 'no-store', ...options });
    const value = await response.json();
    if (!response.ok) {
      const error = new Error(value.error || 'Local operation failed');
      error.status = response.status;
      error.approvalDenied = value.approval === 'denied';
      throw error;
    }
    return value;
  }
  // Only keep the current tab's sanitized summaries in memory. An omitted
  // revision evicts a removed source. A restarted server issues new revisions.
  let hosts = new Map();
  async function overview() {
    const known = hosts.size ? '&known=' + [...hosts.keys()].join(',') : '';
    const data = await request('/api/state?view=overview' + known);
    if (data.schema !== 'eden.overview/v1') return data;
    const updated = new Map();
    data.hosts = data.hosts.map((host) => {
      if (host.unchanged) {
        host = hosts.get(host.revision);
        if (!host) throw new Error('Missing local observation. Refresh the environment.');
      } else if (host.fleet?.rows) {
        host.fleet.containers = host.fleet.rows.map((values) => {
          const row = Object.fromEntries(data.columns.map((key, index) => [key, values[index]]));
          row.usage = { memory_bytes: row.memory_bytes, cpu_pct: row.cpu_pct };
          return row;
        });
        delete host.fleet.rows;
      }
      if (host.revision) updated.set(host.revision, host);
      return { ...host };
    });
    hosts = updated;
    return data;
  }
  try {
    const session = token
      ? await request('/api/session', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ token }),
        })
      : await request('/api/session');
    window.edenApi = Object.freeze({
      ready: true,
      launchHosted: session.launchHosted === true,
      state: overview,
      tool,
      catalogStatus: (signal) => request('/api/projects/status', { signal: readSignal(signal) }),
      availability: (payload) =>
        request('/api/projects/availability', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Eden-CSRF': session.csrf },
          body: JSON.stringify(payload),
          signal: AbortSignal.timeout(payload.action === 'confirm' ? 300000 : 30000),
        }),
      checkSites: () =>
        request('/api/projects/sites', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Eden-CSRF': session.csrf },
          body: '{}',
          signal: AbortSignal.timeout(15000),
        }),
      refreshCatalog: () =>
        request('/api/projects/refresh', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Eden-CSRF': session.csrf },
          body: '{}',
          signal: AbortSignal.timeout(15000),
        }),
      memory,
      observation: (revision, workload, signal) =>
        request(
          '/api/observation?revision=' +
            encodeURIComponent(revision) +
            (workload ? '&workload=' + encodeURIComponent(workload) : ''),
          { signal: readSignal(signal) },
        ),
      connections: () => request('/api/connections'),
      mitigation: (payload, signal) =>
        request('/api/mitigation', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Eden-CSRF': session.csrf },
          body: JSON.stringify(payload),
          signal,
        }),
      response: (payload, signal) =>
        request('/api/response', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Eden-CSRF': session.csrf },
          body: JSON.stringify(payload),
          signal,
        }),
      threats: (payload, history = '', signal) =>
        request(
          '/api/threats' + (!payload && history ? '?history=' + encodeURIComponent(history) : ''),
          payload
            ? {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-Eden-CSRF': session.csrf },
                body: JSON.stringify(payload),
                signal,
              }
            : { signal },
        ),
      servers: (payload) =>
        request(
          '/api/servers',
          payload
            ? {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-Eden-CSRF': session.csrf },
                body: JSON.stringify(payload),
              }
            : {},
        ),
      evidence: (query, signal) =>
        request('/api/evidence' + (query ? '?' + query.toString() : ''), { signal: readSignal(signal) }),
      file: (name) => '/api/evidence/file?name=' + encodeURIComponent(name),
      /** @param {OperatorCommand} payload @returns {Promise<ActionResult>} */
      action: (payload) =>
        request('/api/action', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-Eden-CSRF': session.csrf,
            Prefer: 'return=minimal',
          },
          body: JSON.stringify(payload),
        }),
      logout: () =>
        request('/api/logout', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Eden-CSRF': session.csrf },
          body: '{}',
        }),
    });
    window.dispatchEvent(new CustomEvent('eden-ready'));
  } catch (error) {
    window.edenAuthError = error.message;
    window.dispatchEvent(new CustomEvent('eden-auth-error', { detail: error.message }));
    if (document.querySelector('.connection-state')) return;
    const root = document.querySelector('#page-view') || document.body;
    const notice = document.createElement('p');
    notice.setAttribute('role', 'alert');
    notice.textContent =
      'Private console session unavailable. Reopen the launch link from the local operator process.';
    root.append(notice);
  }
})();
