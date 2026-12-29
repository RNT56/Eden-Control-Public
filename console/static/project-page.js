import {
  local,
  E,
  list,
  date,
  short,
  node,
  add,
  badge,
  button,
  heading,
  field,
  input,
  select,
  panel,
  empty,
  pairs,
  projectRows,
  mutate,
  dialog,
  createMission,
  factTree
} from './operator-ui.js';
import { lessons } from './project-memory.js';
import { siteLabels, siteBadge, siteSummary } from './site-review.js';

// Filter and selection share one projection, including the configured hostname.
export function projectSelection(rows, selected, status, search) {
  const query = search.trim().toLowerCase();
  const ids = new Set();
  for (const { id, repository, site } of rows) {
    if (status && status !== site.status) continue;
    const terms = [id, repository, siteLabels[site.status], site.provider, site.host].join(' ').toLowerCase();
    if (terms.includes(query)) ids.add(id);
  }
  return { ids, selected: ids.has(selected) ? selected : null };
}

const projectView = { tab: 'Overview', filter: '', query: '', status: 'all', offset: 0 };
const resolutions = {
  'branch-protection-unconfirmed': [
    'Check branch protection',
    'Review the default branch rules in GitHub, then refresh to confirm the setting.',
    '/settings/rules',
  ],
  'github-metadata-unavailable-or-incomplete': [
    'Check repository access',
    'Confirm the repository name, GitHub CLI access and inventory limits, then refresh.',
    '',
  ],
  'operator-scope-required': [
    'Define a bounded task',
    'Plan one objective and its acceptance criteria. The operator must separately approve the exact issue and revision.',
  ],
  'project-qualification-required': [
    'Collect qualification evidence',
    'Review the project policy, runner isolation and repeatable tests with the release owner.',
  ],
  'hosted-checks-unavailable': [
    'Review available checks',
    'Identify an approved test profile with the project owner. Respect local-only requirements.',
    '/actions',
  ],
  'recorded-pauses-require-project-review': [
    'Check documented pauses',
    'Read the source locations under Workflows before considering any CI change.',
  ],
  'repository-disabled-or-archived': [
    'Check project ownership',
    'Confirm with the owner whether this repository should remain inactive.',
    '',
  ],
  'workflow-metadata-requires-review': [
    'Verify workflow definitions',
    'Review the workflow list at the recorded revision.',
    '/actions',
  ],
  'workflow-trigger-review-required': [
    'Verify workflow triggers',
    'Check which events can run each workflow at this revision.',
    '/actions',
  ],
  'workflow-source-unavailable': [
    'Check workflow source access',
    'Confirm source availability at the recorded revision and retry the inventory.',
    '/actions',
  ],
};
function projectLink(project, path, title) {
  const link = node('a', 'btn', title);
  link.href = 'https://github.com/' + project.repository + path;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  return link;
}
function projectOverview(detail, state, p, tab) {
  const todo = node('div', 'project-actions');
  todo.append(node('h2', '', p.blockers.length ? 'Next steps' : 'No outstanding steps'));
  for (const key of p.blockers) {
    const [title, hint, path] = resolutions[key] || [
      key.replaceAll('-', ' '),
      'Verify this requirement with the project owner.',
    ];
    const row = add(node('details', 'pm-action'), node('summary', '', title), node('p', 'mc-hint', hint));
    if (path !== undefined) row.append(projectLink(p, path, 'GitHub ↗'));
    if (key.startsWith('recorded-pauses')) row.append(button('View findings', () => tab('Workflows')));
    else if (key === 'project-qualification-required')
      row.append(button('Review progress', () => E().navigate('settings')));
    else if (path === undefined)
      row.append(
        button('Plan mission', () => createMission(state, title + ' for ' + p.repository + '. ' + hint)),
      );
    todo.append(row);
  }
  detail.append(todo);
  const facts = add(node('details', 'project-data mission-disclosure'), node('summary', '', 'Repository details'));
  const health = node('div', 'pm-checks');
  for (const [label, pass] of Object.entries(p.health.checks))
    health.append(add(node('div', pass ? 'met' : ''), node('span', '', pass ? '✓' : '–'), label));
  add(facts, node('h3', '', 'Repository health · ' + p.health.score + ' / 100'), health);
  const identity = panel(
    p.repository,
    'Catalog key “' + p.id + '” maps to ' + p.repository + ' in your private connection settings.',
  );
  identity.append(
    add(
      node('div', 'mc-panel-body'),
      pairs([
        ['Observed', p.observed_at ? date(p.observed_at) : 'Unavailable'],
        ['Qualification', p.qualified ? 'Qualified' : 'Unqualified'],
        ['Repository ID', p.repository_id],
        ['Default branch', p.default_branch],
        ['Revision', short(p.head_sha)],
        ['Visibility', p.visibility],
        ['Inventory status', p.readiness],
      ]),
    ),
  );
  facts.append(identity);
  boundariesPanel(facts, state, p);
  detail.append(facts);
}
function dependencyPanel(detail, state, p, rows, choose) {
  const map = p.dependencies;
  const label = (key) => rows.find((r) => r.id === key)?.repository || key;
  const box = panel(
    'Dependency map',
    'Links you add stay local.',
  );
  for (const [direction, heading] of [
    ['outgoing', 'Depends on'],
    ['incoming', 'Used by'],
  ]) {
    const group = add(node('div', 'pm-edge-group'), node('h3', 'eyebrow', heading));
    if (!map[direction].length) group.append(node('p', 'mc-hint', 'No direct links recorded.'));
    for (const [key, source] of map[direction]) {
      const row = add(
        node('div', 'pm-edge'),
        button(label(key), () => choose(key), 'pm-jump'),
        badge(source),
      );
      if (source === 'Operator' && direction === 'outgoing')
        row.append(
          button('Remove', () => {
            dialog(
              'Remove dependency link?',
              'Only the local operator link will be removed. Both repositories stay unchanged.',
              (body, form, submit, modal) => {
                body.append(pairs([['Project', label(p.id)], ['Depends on', label(key)]]));
                form.querySelector('.mc-dialog-footer button').autofocus = true;
                submit.textContent = 'Remove link';
                submit.className = 'btn mc-danger';
                form.addEventListener('submit', (event) => {
                  event.preventDefault();
                  mutate(
                    state,
                    { action: 'remove-dependency', version: state.control.version, source: p.id, target: key },
                    submit,
                    () => modal.close(),
                  );
                });
              },
            );
          }),
        );
      group.append(row);
    }
    box.append(group);
  }
  const choices = rows.filter(
    (r) => r.id !== p.id && !map.outgoing.some(([key, source]) => key === r.id && source === 'Operator'),
  );
  if (choices.length) {
    const target = select(choices.map((r) => [r.id, r.repository]));
    box.append(
      add(
        node('div', 'pm-edge-group pm-link-form'),
        field('Record a dependency on', target),
        button(
          'Add link',
          (event) =>
            mutate(
              state,
              {
                action: 'add-dependency',
                version: state.control.version,
                source: p.id,
                target: target.value,
              },
              event.currentTarget,
            ),
          'btn primary',
        ),
      ),
    );
  }
  detail.append(box);
  const shared = panel(
    'Shared packages',
    map.package_count == null
      ? 'No readable root package.json for this checkout.'
      : map.package_count +
          ' declared packages in the local checkout. Sharing a package does not establish a direct dependency.',
  );
  for (const [key, names] of map.shared) {
    shared.append(
      add(
        node('div', 'pm-edge-group'),
        button(label(key) + ' · ' + names.length, () => choose(key), 'pm-jump'),
        node('p', 'mc-hint mono', names.join(', ')),
      ),
    );
  }
  if (map.package_count != null && !map.shared.length)
    shared.append(
      node('p', 'pm-edge-group mc-hint', 'No shared packages found in the available manifests.'),
    );
  detail.append(shared);
}
function renderProjects(container, state) {
  const rows = projectRows(state),
    view = projectView;
  const updated = state.catalog?.generated_at;
  let selected = rows.find((p) => p.id === local.project) || rows[0];
  const status = node('span', 'mc-hint');
  status.setAttribute('role', 'status');
  const sitesButton = button('Check sites', () => check(false, true), 'btn');
  const sync = button('Refresh GitHub', () => check(true), 'btn');
  const stamp = node('div', 'pm-stamp', updated ? 'Inventory · ' + date(updated) : 'No inventory yet');
  const title = heading('Projects', '');
  const options = node('div', 'project-options');
  options.id = 'project-options';
  options.setAttribute('popover', 'auto');
  const more = node('button', 'project-menu');
  more.type = 'button';
  more.setAttribute('aria-label', 'Project filters and sync');
  more.title = 'Filter and sync';
  more.innerHTML = E().icon('settings');
  more.popoverTargetElement = options;
  function positionMenu(menu, anchor) {
    const rect = anchor.getBoundingClientRect();
    const available = window.visualViewport;
    const top = available?.offsetTop || 0;
    const height = available?.height || innerHeight;
    const width = Math.min(innerWidth - 24, menu === options ? 272 : 380);
    const left = menu === options ? rect.right - width : rect.left;
    menu.style.width = width + 'px';
    menu.style.left = Math.max(12, Math.min(left, innerWidth - width - 12)) + 'px';
    const y = Math.max(8, Math.min(rect.bottom - top + 5, height * 0.32));
    menu.style.top = top + y + 'px';
    menu.style.maxHeight = Math.max(0, height - y - 10) + 'px';
  }
  options.addEventListener('beforetoggle', (event) => {
    if (event.newState === 'open') positionMenu(options, more);
  });
  const utility = add(node('div', 'project-utility'), sitesButton, sync, stamp, status);
  title.querySelector('.mc-heading-actions').append(more);
  const side = add(node('aside', 'pm-list'), title, options);
  options.append(utility);
  let timer,
    cleanup,
    disposed = false,
    sequence = 0;
  let hosting = state.hosting || { sites: {}, enabled: false };
  sitesButton.hidden = !Object.values(hosting.sites).some((site) => site.host);
  const initial = state.catalog_sync;
  let lastInfo = initial;
  function show(info) {
    lastInfo = info;
    clearTimeout(timer);
    const running = info.state === 'running';
    const wait = Math.max(0, info.retry_at * 1000 - Date.now());
    const labels = {
      disabled: 'GitHub sync off',
      invalid: 'Inventory file invalid · check the local catalog',
      running: 'Reading GitHub…',
      failed: 'Refresh failed · showing saved records',
      partial: 'Partial refresh · review unavailable projects',
      idle: 'Hourly read-only sync',
      current: 'Up to date · hourly sync',
    };
    status.textContent =
      info.state === 'idle' && state.catalog?.sync_failed?.length
        ? labels.partial
        : labels[info.state] || 'Refresh status unavailable';
    sync.disabled = running || wait > 0 || ['disabled', 'invalid'].includes(info.state);
    sync.textContent = running
      ? 'Refreshing…'
      : wait > 0
        ? 'Retry in ' + Math.ceil(wait / 1000) + 's'
        : 'Refresh GitHub';
    const pending = hosting.running;
    const delay = Math.max(0, hosting.retry_at * 1000 - Date.now());
    sitesButton.disabled = pending || delay > 0 || !hosting.enabled;
    sitesButton.textContent = pending
      ? 'Checking sites…'
      : !hosting.enabled
        ? 'Site checks off'
        : 'Check sites';
    sitesButton.title =
      delay > 0 ? 'Available one minute after the last check' : 'Check linked homepages over HTTPS';
    if (info.state !== 'disabled' || (hosting.enabled && !sitesButton.hidden)) {
      const interval = pending ? 1000 : running ? 1800 : 30000;
      timer = setTimeout(
        () => check(false),
        Math.min(interval, delay ? delay + 50 : Infinity, wait ? Math.min(wait + 50, 5000) : Infinity),
      );
    }
  }
  function sitesDue() {
    const now = Date.now() / 1000;
    return (
      hosting.enabled &&
      !hosting.running &&
      now >= hosting.retry_at &&
      Object.values(hosting.sites).some(
        (site) =>
          site.host &&
          (!site.checked_at || site.checked_at > now || now - site.checked_at >= hosting.interval),
      )
    );
  }
  let catalogRead;
  async function check(manual, sites = false) {
    if (disposed) return;
    catalogRead?.abort();
    catalogRead = manual || sites ? null : new AbortController();
    const request = ++sequence;
    clearTimeout(timer);
    if (manual) sync.disabled = true;
    if (sites) sitesButton.disabled = true;
    try {
      if (sites) {
        const result = await E().api.checkSites();
        if (disposed || request !== sequence) return;
        hosting = result;
        paintSites();
        show(lastInfo);
        return;
      }
      const info = await (manual ? E().api.refreshCatalog() : E().api.catalogStatus(catalogRead.signal));
      if (disposed || request !== sequence) return;
      if (info.completed !== initial.completed && info.state !== 'running') {
        E().navigate('projects');
        return;
      }
      if (info.hosting && rows.length) {
        hosting = info.hosting;
        paintSites();
      }
      show(info);
      if (!document.hidden && sitesDue()) check(false, true);
    } catch {
      if (disposed || request !== sequence) return;
      if (rows.length) paintSites();
      show(sites ? lastInfo : { state: 'error', retry_at: 0 });
      if (sites) sitesButton.textContent = 'Retry site check';
    }
  }
  show(initial);
  let railObserver, expiryTimer, detachPicker;
  function resume() {
    if (!document.hidden && !disposed) {
      paintSites();
      if (sitesDue() || hosting.running) check(false);
    }
  }
  const stop = () => {
    disposed = true;
    catalogRead?.abort();
    railObserver?.disconnect();
    detachPicker?.();
    document.removeEventListener('visibilitychange', resume);
    clearTimeout(expiryTimer);
    clearTimeout(timer);
    cleanup?.();
  };
  if (!rows.length) {
    container.append(
      side,
      empty(
        'Inventory unavailable',
        'Set up your private project list using docs/connections.md. When sync is enabled, choose Refresh GitHub.',
      ),
    );
    return stop;
  }
  const metric = node('div', 'project-filters');
  options.prepend(metric);
  metric.setAttribute('role', 'group');
  metric.setAttribute('aria-label', 'Filter by public site status');
  let active = '';
  const counts = {};
  for (const kind of Object.keys(siteLabels)) {
    const item = button(
      '',
      () => {
        active = active === kind ? '' : kind;
        options.hidePopover();
        more.focus({ preventScroll: true });
        filter.value = '';
        applyFilter();
        const first = choices.find((c) => !c.choice.hidden);
        if (first && !choices.some((c) => c.row === selected && !c.choice.hidden)) choose(first.row.id);
      },
      'pm-count',
    );
    item.title = 'Filter projects · click again to clear';
    counts[kind] = add(item, siteBadge(kind), node('strong'));
    metric.append(item);
  }
  const totals = node(
    'span',
    'pm-totals',
    [
      rows.filter((r) => r.inventory_complete).length + ' / ' + rows.length + ' inventoried',
      rows.filter((r) => r.qualified).length + ' qualified',
      rows.reduce((n, r) => n + list(r.workflows).length, 0) + ' workflows',
      rows.reduce((n, r) => n + (r.memory?.pending || 0), 0) + ' pending lessons',
    ].join(' · '),
  );
  utility.append(totals);
  const rail = node('div', 'mc-project-rail');
  const filter = input('search', view.filter, { placeholder: 'Find a project', maxLength: 100 });
  filter.setAttribute('aria-label', 'Find a project');
  const detail = node('div', 'mc-project-detail');
  const search = node('div', 'project-search');
  const glass = node('span');
  glass.innerHTML = E().icon('search');
  add(search, glass, filter);
  const clearFilter = button('', () => {
    active = '';
    applyFilter();
    filter.focus();
  }, 'project-clear');
  clearFilter.hidden = true;
  const compact = matchMedia('(max-width: 860px), (max-height: 569px)');
  const browser = add(node('div', 'project-browser'), search, clearFilter, rail);
  const picker = node('button', 'project-picker');
  picker.type = 'button';
  picker.popoverTargetElement = browser;
  browser.id = 'project-browser';
  browser.setAttribute('role', 'group');
  browser.setAttribute('aria-label', 'Choose a project');
  browser.addEventListener('beforetoggle', (event) => {
    if (event.newState === 'open') positionMenu(browser, picker);
  });
  browser.addEventListener('toggle', () => {
    if (browser.matches(':popover-open')) {
      // Input and arrow navigation may precede the queued toggle event.
      if (browser.contains(document.activeElement)) return;
      const current = rail.querySelector('.selected:not([hidden])');
      (current || filter).focus({ preventScroll: true });
      current?.scrollIntoView({ block: 'nearest' });
    } else if (compact.matches && filter.value) {
      // A dismissed search must never leave the project hidden.
      filter.value = '';
      applyFilter();
    }
  });
  const toolbar = title.querySelector('.mc-heading-actions');
  const plan = button('Plan mission', () => createMission(state, 'Review ' + selected.repository), 'btn primary plan-project');
  side.append(browser);
  container.append(add(node('div', 'mc-project-layout'), side, detail));
  const choices = rows.map((row) => {
    const choice = button('', () => choose(row.id), 'mc-project-choice');
    const label = row.repository.split('/').pop();
    const siteLine = node('div', 'pm-site-line');
    add(choice, node('span', 'project-name', label), siteLine);
    rail.append(choice);
    return { choice, row, siteLine };
  });
  const noMatches = node('p', 'mc-hint', 'No matching projects');
  noMatches.setAttribute('role', 'status');
  rail.append(noMatches);
  filter.addEventListener('keydown', (event) => {
    if (event.isComposing || !['ArrowDown', 'Enter'].includes(event.key)) return;
    const matches = choices.filter(({ choice }) => !choice.hidden);
    if (!matches.length) return;
    event.preventDefault();
    if (event.key === 'Enter' && matches.length === 1) matches[0].choice.click();
    else matches[0].choice.focus();
  });
  rail.addEventListener('keydown', (event) => {
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    const visible = choices.filter(({ choice }) => !choice.hidden).map(({ choice }) => choice);
    const index = visible.indexOf(event.target);
    if (index < 0) return;
    event.preventDefault();
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? visible.length - 1
      : index + (event.key === 'ArrowDown' ? 1 : -1);
    (next < 0 ? filter : visible[Math.min(next, visible.length - 1)]).focus();
  });
  function arrange() {
    if (compact.matches) {
      if (filter.value && !choices.some(({ choice, row }) => row === selected && !choice.hidden))
        filter.value = '';
      browser.popover = 'auto';
      toolbar.append(plan);
      title.querySelector('h1').replaceChildren(picker);
    } else {
      browser.removeAttribute('popover');
      browser.removeAttribute('style');
      title.querySelector('h1').textContent = 'Projects';
      detail.querySelector('.pm-intro')?.append(plan);
    }
    const link = container.querySelector('.project-repo-link');
    if (link) {
      if (compact.matches) utility.prepend(link);
      else plan.before(link);
    }
    applyFilter();
  }
  function positionOpenMenus() {
    if (options.matches(':popover-open')) positionMenu(options, more);
    if (browser.matches(':popover-open')) positionMenu(browser, picker);
  }
  compact.addEventListener('change', arrange);
  window.addEventListener('resize', positionOpenMenus);
  window.visualViewport?.addEventListener('resize', positionOpenMenus);
  window.visualViewport?.addEventListener('scroll', positionOpenMenus);
  detachPicker = () => {
    compact.removeEventListener('change', arrange);
    window.removeEventListener('resize', positionOpenMenus);
    window.visualViewport?.removeEventListener('resize', positionOpenMenus);
    window.visualViewport?.removeEventListener('scroll', positionOpenMenus);
  };
  function changedSite(key, result) {
    if (disposed) return;
    if (result) {
      hosting.sites[key] = result;
      paintSites();
    }
    check(false);
  }
  function paintSites() {
    clearTimeout(expiryTimer);
    let expiry = Infinity;
    const previous = selected.site;
    const totals = { online: 0, offline: 0, github: 0, unknown: 0 };
    const now = Date.now() / 1000;
    for (const { row, choice, siteLine } of choices) {
      const info = hosting.sites[row.id] || { status: 'unknown', reason: 'Hosting details unavailable' };
      row.site =
        info.checked_at && (info.checked_at > now || now >= info.expires_at)
          ? { ...info, status: 'unknown', reason: 'Site check expired' }
          : info;
      const { status, host } = row.site;
      totals[status]++;
      if (info.expires_at > now) expiry = Math.min(expiry, info.expires_at);
      siteLine.replaceChildren(siteBadge(status));
      siteLine.title = siteLabels[status];
      choice.title = [row.repository, 'Repository health ' + row.health.score + '/100', host]
        .filter(Boolean)
        .join(' · ');
    }
    for (const [key, item] of Object.entries(counts)) {
      item.lastChild.textContent = totals[key];
      item.disabled = !totals[key];
    }
    if (!totals[active] || selected.site.status !== active) active = '';
    if (Number.isFinite(expiry)) expiryTimer = setTimeout(paintSites, Math.max(50, (expiry - now) * 1000));
    if (JSON.stringify(previous) !== JSON.stringify(selected.site))
      detail.querySelector('.pm-hosting')?.replaceWith(siteSummary(selected, changedSite));
    applyFilter();
  }
  function applyFilter() {
    view.filter = filter.value;
    const viewState = projectSelection(rows, selected.id, active, view.filter);
    for (const [key, item] of Object.entries(counts))
      item.setAttribute('aria-pressed', String(active === key));
    for (const { choice, row } of choices) choice.hidden = !viewState.ids.has(row.id);
    clearFilter.hidden = !active;
    clearFilter.textContent = active ? siteLabels[active] + ' ×' : '';
    const visible = viewState.ids.size;
    noMatches.hidden = visible !== 0;
    more.classList.toggle('has-filter', Boolean(active));
    const hidden = !compact.matches && viewState.selected === null;
    if (hidden) {
      cleanup?.();
      cleanup = null;
      detail.replaceChildren(node('p', 'mc-hint', visible ? 'Select a visible project to inspect it.' : 'No matching projects.'));
      detail.dataset.unselected = 'true';
    } else if (detail.dataset.unselected) {
      delete detail.dataset.unselected;
      tab(view.tab);
    }
  }
  filter.placeholder = 'Search';
  filter.oninput = applyFilter;
  function revealSelection() {
    const selectedButton = rail.querySelector('.selected');
    if (selectedButton && !selectedButton.hidden && rail.scrollWidth > rail.clientWidth)
      rail.scrollLeft = selectedButton.offsetLeft;
  }
  function choose(key) {
    const row = rows.find((p) => p.id === key);
    if (!row) return;
    const picking = browser.matches(':popover-open');
    if (picking) {
      filter.value = '';
      applyFilter();
      browser.hidePopover();
      picker.focus({ preventScroll: true });
    }
    if (local.project !== key) Object.assign(view, { query: '', offset: 0, status: 'all', scope: 'one' });
    local.project = key;
    delete detail.dataset.unselected;
    selected = row;
    if (choices.find((c) => c.row === row).choice.hidden) {
      filter.value = '';
      active = '';
      applyFilter();
    }
    for (const { choice, row } of choices) {
      choice.classList.toggle('selected', row === selected);
      choice.setAttribute('aria-pressed', String(row === selected));
    }
    tab(view.tab);
    revealSelection();
    if (picking) container.closest('.main-shell').scrollTop = 0;
  }
  function tab(name) {
    cleanup?.();
    cleanup = null;
    view.tab = name;
    const p = selected;
    const label = p.repository.split('/').pop();
    picker.replaceChildren(node('span', '', label));
    picker.title = p.repository;
    picker.setAttribute('aria-label', 'Switch project · ' + label);
    const intro = node('div', 'pm-intro');
    const repoLink = projectLink(p, '', 'GitHub ↗');
    repoLink.title = p.repository;
    repoLink.classList.add('project-repo-link');
    utility.querySelector('.project-repo-link')?.remove();
    const stale = p.refresh_failed || !p.inventory_complete || !p.health.checks['Current inventory'];
    if (stale) {
      const warning = button(p.refresh_failed ? 'Sync failed' : !p.inventory_complete ? 'Incomplete' : 'Sync needed',
        () => more.click(), 'sync-warning');
      warning.title = 'Inspect the last inventory and sync settings';
      more.setAttribute('aria-description', warning.textContent);
      warning.setAttribute('aria-label', warning.textContent + ' · Open sync settings');
      warning.innerHTML = E().icon('refresh');
      intro.append(warning);
    }
    intro.prepend(node('h2', '', label));
    more.classList.toggle('needs-sync', stale);
    if (!stale) more.removeAttribute('aria-description');
    if (compact.matches) utility.prepend(repoLink);
    else intro.append(repoLink, plan);
    const tabs = node('div', 'pm-tabs');
    tabs.setAttribute('role', 'group');
    tabs.setAttribute('aria-label', 'Project views');
    for (const title of ['Overview', 'Workflows', 'Dependencies', 'Memory']) {
      const item = button(
        title,
        () => {
          tab(title);
          detail.querySelector('.pm-tabs [aria-pressed=true]').focus({ preventScroll: true });
        },
        'pm-tab',
      );
      item.setAttribute('aria-pressed', String(name === title));
      tabs.append(item);
    }
    detail.replaceChildren(intro, siteSummary(p, changedSite), tabs);
    if (name === 'Memory') cleanup = lessons(state, p, detail, view);
    if (name === 'Dependencies') dependencyPanel(detail, state, p, rows, choose);
    if (name === 'Workflows') projectWorkflows(detail, p);
    if (name === 'Overview') {
      projectOverview(detail, state, p, tab);
    }
  }
  if (compact.matches) filter.value = '';
  paintSites();
  arrange();
  if (!detail.dataset.unselected) choose(selected.id);
  if (sitesDue() && !document.hidden) check(false, true);
  document.addEventListener('visibilitychange', resume);
  railObserver = new ResizeObserver(revealSelection);
  railObserver.observe(rail);
  return stop;
}
function projectWorkflows(detail, selected) {
  const workflows = panel('GitHub workflows');
  if (!list(selected.workflows).length)
    workflows.append(
      empty(
        'No workflow evidence available',
        'The inventory has not established any active workflow for this repository.',
      ),
    );
  else {
    const table = node('div', 'mc-workflow-list');
    list(selected.workflows).forEach((flow) => {
      const row = node('div', 'mc-workflow-row');
      add(
        row,
        add(
          node('div'),
          node('strong', '', flow.name || flow.path || flow.id),
          node('p', 'mono mc-hint', flow.path),
        ),
        badge(flow.state || 'unverified'),
        node(
          'span',
          'mc-hint',
          Array.isArray(flow.triggers)
            ? flow.triggers.join(' · ') || 'Trigger unverified'
            : flow.trigger_summary || flow.triggers || flow.trigger || 'Trigger unverified',
        ),
      );
      table.append(row);
    });
    workflows.append(table);
  }
  detail.append(workflows);
  const issues = list(selected.open_issues);
  if (issues.length) {
    const box = panel('Open issues', 'Issue numbers and labels from the read-only GitHub inventory.');
    const body = node('div', 'mc-issue-list');
    issues.forEach((issue) => {
      const row = node('div', 'mc-issue-row');
      const link = node('a', 'mono', '#' + issue.number);
      link.href =
        'https://github.com/' + (selected.repository || selected.id) + '/issues/' + Number(issue.number);
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      add(
        row,
        link,
        ...list(issue.labels).map((label) => badge(typeof label === 'string' ? label : label.name)),
      );
      body.append(row);
    });
    box.append(body);
    detail.append(box);
  }
  if (list(selected.local_pause_findings || selected.pause_findings).length) {
    const box = panel('Local pause findings', 'Recorded source locations from repository runbooks.');
    add(
      box,
      add(node('div', 'mc-panel-body'), factTree(selected.local_pause_findings || selected.pause_findings)),
    );
    detail.append(box);
  }
}
function boundariesPanel(detail, state, selected) {
  const boundaries = panel(
    'Permission boundaries',
    'Repository inventory does not grant execution or publication authority.',
  );
  add(
    boundaries,
    add(
      node('div', 'mc-panel-body'),
      factTree(
        selected.permissions ||
          selected.policy || {
            qualification: selected.qualified === true ? 'qualified' : 'unqualified',
            production_actions: state.control?.capabilities?.production_actions ?? 'Unverified',
            worker: state.control?.capabilities?.worker || 'Unverified',
          },
      ),
    ),
  );
  detail.append(boundaries);
}

export { renderProjects };
