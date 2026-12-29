const roles = ['architect', 'implementer', 'reviewer', 'verifier'];
const roleNames = {
  architect: 'Architect',
  implementer: 'Implementer',
  reviewer: 'Reviewer',
  verifier: 'Verifier',
};
const local = {
  mission: null,
  role: 'architect',
  project: null,
  dryRuns: new Map(),
  rehearsals: new Map(),
};
const E = () => window.Eden;
const list = (value) => (Array.isArray(value) ? value : []);
const text = (value) => (value == null ? 'Unverified' : String(value));
const date = (value) =>
  value
    ? new Date(Number(value) * 1000).toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      })
    : 'No expiry recorded';
const short = (value) => (value ? String(value).slice(0, 12) : 'Unverified');
const repository = (mission) => mission.repository || mission.project || '';
function node(tag, className, content) {
  const item = document.createElement(tag);
  if (className) item.className = className;
  if (content !== undefined && content !== null) item.textContent = String(content);
  return item;
}
function add(parent, ...items) {
  items
    .flat()
    .filter(Boolean)
    .forEach((item) => parent.append(item));
  return parent;
}
function badge(value) {
  const label = text(value).replaceAll('-', ' ');
  const tone = /completed|approved|accepted|inventory-complete/.test(value)
    ? ' success'
    : /failed|rejected|emergency|expired/.test(value)
      ? ' danger'
      : /paused|waiting|pending|blocked|unqualified/.test(value)
        ? ' warning'
        : '';
  return node('span', 'badge' + tone, label);
}
function button(label, fn, className = 'btn', disabled = false) {
  const item = node('button', className, label);
  item.type = 'button';
  item.disabled = disabled;
  item.addEventListener('click', fn);
  return item;
}
function heading(title, description, actions = []) {
  const item = node('div', 'mc-page-heading');
  const copy = add(
    node('div'),
    node('h1', '', title),
    description ? node('p', 'mc-subtitle', description) : null,
  );
  return add(item, copy, add(node('div', 'mc-heading-actions'), actions));
}
function field(label, input, hint = '') {
  const wrapper = node('label', 'field mc-field');
  add(wrapper, node('span', 'mc-label', label), input);
  if (hint) wrapper.append(node('span', 'mc-hint', hint));
  return wrapper;
}
function input(type, value = '', props = {}) {
  const item = node('input', 'mc-input');
  item.type = type;
  item.value = value;
  Object.entries(props).forEach(([key, val]) => {
    if (val != null) item[key] = val;
  });
  return item;
}
function select(options, selected) {
  const item = node('select', 'mc-input');
  for (const [value, label] of options) {
    const option = node('option', '', label);
    option.value = value;
    item.append(option);
  }
  if (selected !== undefined) item.value = selected;
  return item;
}
function panel(title, subtitle, action) {
  const box = node('section', 'panel mc-panel');
  const header = node('div', 'panel-header');
  add(
    header,
    add(node('div'), node('h2', 'section-title', title), subtitle ? node('p', 'mc-hint', subtitle) : null),
    action,
  );
  box.append(header);
  return box;
}
function empty(title, detail, action) {
  return add(
    node('div', 'empty-state mc-empty'),
    node('div', 'mc-empty-symbol', '◇'),
    node('h3', '', title),
    node('p', 'muted', detail),
    action,
  );
}
function pairs(items) {
  const grid = node('dl', 'mc-pairs');
  for (const [name, value] of items)
    add(
      grid,
      node('dt', '', name),
      node('dd', name.toLowerCase().includes('revision') ? 'mono' : '', text(value)),
    );
  return grid;
}
function projectRows(state) {
  return Object.entries(state.catalog?.projects || {}).map(([id, value]) => ({ ...value, id }));
}
function actor(state) {
  return state.authenticated_actor || state.auth?.actor || state.control?.authenticated_actor;
}
function actorInput(state) {
  const established = state.authenticated_actor || state.auth?.actor || state.control?.authenticated_actor;
  if (established)
    return add(
      node('div', 'mc-identity'),
      node('span', 'mc-dot'),
      node('span', '', 'Operator ' + established),
    );
  return node(
    'p',
    'mc-hint',
    'Authenticated operator identity is unavailable. Refresh the local session before making changes.',
  );
}
async function mutate(state, payload, source, after) {
  const failure = source?.closest('.mc-dialog')?.querySelector('.mc-dialog-error');
  function report(message) {
    if (!failure?.isConnected) return E().toast(message, 'error');
    failure.textContent = message;
  }
  if (failure) failure.textContent = '';
  if (!actor(state)) {
    report('Refresh the authenticated local session before recording an action.');
    return;
  }
  const originalLabel = source?.textContent;
  if (source) {
    source.disabled = true;
    source.setAttribute('aria-busy', 'true');
    if (payload.action === 'run-rehearsal-stage') source.textContent = 'Running reviewed role…';
  }
  try {
    const response = await E().api.action({ ...payload, actor: actor(state) });
    if (response?.ok === false)
      throw new Error(response.error || response.message || response.status || 'Action was declined');
    if (after) after(response);
    E().toast(
      payload.action === 'run-rehearsal-stage'
        ? 'Reviewed stage finished. Inspect its result.'
        : payload.action === 'create-rehearsal'
          ? 'Sample rehearsal prepared. Approve its first stage to begin.'
          : 'Operator record updated.',
      'success',
    );
    await E().refresh({ silent: true });
  } catch (error) {
    report(error.message || 'The action could not be completed.');
    try {
      await E().refresh({ silent: true });
    } catch {}
  } finally {
    if (source?.isConnected) {
      source.disabled = false;
      source.removeAttribute('aria-busy');
      source.textContent = originalLabel;
    }
  }
}
let dialogSequence = 0;
function dialog(title, intro, build) {
  const opener = document.activeElement;
  const modal = node('dialog', 'mc-dialog');
  const heading = node('h2', '', title);
  heading.id = 'dialog-title-' + (++dialogSequence);
  modal.setAttribute('aria-labelledby', heading.id);
  const form = node('form', 'mc-dialog-form');
  const header = add(node('header', 'mc-dialog-header'), heading);
  form.append(header);
  const body = node('div', 'mc-dialog-body');
  const content = node('div', 'mc-dialog-content');
  if (intro) body.append(node('p', 'mc-subtitle', intro));
  body.append(content);
  const error = node('div', 'mc-dialog-error');
  error.setAttribute('role', 'alert');
  form.append(body, error);
  const footer = node('div', 'mc-dialog-footer');
  const close = button('Cancel', () => modal.close());
  const submit = node('button', 'btn primary', 'Save');
  submit.type = 'submit';
  add(footer, close, submit);
  form.append(footer);
  modal.append(form);
  document.body.append(modal);
  const description = form.querySelector('.mc-subtitle');
  if (description) {
    if (title === 'New mission') description.classList.add('sr-only');
    description.id = heading.id + '-description';
    modal.setAttribute('aria-describedby', description.id);
  }
  modal.addEventListener('close', () => {
    modal.remove();
    // The browser restores focus before it delivers the queued close event.
    // Only supply a fallback if the user hasn't already moved to another control.
    if (document.activeElement === document.body && opener?.isConnected)
      opener.focus({ preventScroll: true });
  });
  build(content, form, submit, modal);
  modal.showModal();
  return modal;
}
function createMission(state, suggestion = '') {
  dialog(
    'New mission',
    'Select a project and describe the intended outcome.',
    (body, form, submit, modal) => {
      const catalog = projectRows(state);
      const repos = catalog.map((row) => [row.repository || row.id, row.repository || row.id]);
      const repo = select(
        repos,
        local.project ? catalog.find((row) => row.id === local.project)?.repository : undefined,
      );
      const objective = node('textarea', 'mc-input mc-textarea');
      if (typeof suggestion === 'string') objective.value = suggestion;
      objective.required = true;
      objective.maxLength = 4000;
      objective.placeholder = 'Describe the outcome and the acceptance evidence.';
      const expires = input('datetime-local');
      add(
        body,
        actorInput(state),
        repos.length
          ? field('Project', repo)
          : node('p', 'pm-warning', 'No projects available. Refresh the project inventory and try again.'),
        field('Objective', objective),
        field('Expires at', expires, 'Leave empty to use the protected runtime default.'),
      );
      submit.textContent = 'Create mission';
      submit.disabled = !repos.length || !actor(state);
      form.addEventListener('submit', async (event) => {
        event.preventDefault();
        const payload = {
          action: 'create-mission',
          repository: repo.value,
          objective: objective.value.trim(),
        };
        if (expires.value) payload.expires_at = Math.floor(new Date(expires.value).getTime() / 1000);
        await mutate(state, payload, submit, (response) => {
          local.mission =
            response.result?.mission_id || response.result?.mission?.id || response.result?.id || null;
          modal.close();
        });
      });
    },
  );
}
function factTree(value, depth = 0) {
  if (value == null) return node('p', 'muted', 'No observation recorded.');
  if (typeof value !== 'object') return node('span', '', text(value));
  if (Array.isArray(value)) {
    if (!value.length) return node('span', 'muted', 'None recorded');
    const ul = node('ul', 'mc-fact-list');
    value.forEach((item) => ul.append(add(node('li'), factTree(item, depth + 1))));
    return ul;
  }
  const dl = node('dl', 'mc-facts');
  for (const [key, item] of Object.entries(value)) {
    if (depth > 4) continue;
    add(
      dl,
      node('dt', '', key.replaceAll('_', ' ')),
      add(
        node('dd'),
        (key === 'at' || key.endsWith('_at')) && typeof item === 'number' && item > 1000000000
          ? node('span', '', date(item))
          : factTree(item, depth + 1),
      ),
    );
  }
  return dl;
}

export {
  roles,
  roleNames,
  local,
  E,
  list,
  text,
  date,
  short,
  repository,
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
  actor,
  actorInput,
  mutate,
  dialog,
  createMission,
  factTree
};
