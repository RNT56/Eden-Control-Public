import {
  roles,
  roleNames,
  list,
  text,
  date,
  node,
  add,
  badge,
  button,
  heading,
  field,
  select,
  panel,
  empty,
  pairs,
  projectRows,
  actorInput,
  mutate,
  dialog,
  factTree
} from './operator-ui.js';

function resetStop(state) {
  dialog(
    'Reset the local emergency stop',
    'Review the incident and record the recovery reason. Existing stage approvals remain revoked.',
    (body, form, submit, modal) => {
      const reason = node('textarea', 'mc-input mc-textarea');
      reason.required = true;
      reason.maxLength = 1000;
      add(body, field('Verified recovery and reason to resume', reason));
      submit.textContent = 'Reset emergency stop';
      form.addEventListener('submit', (event) => {
        event.preventDefault();
        mutate(
          state,
          {
            action: 'reset-emergency-stop',
            reason: reason.value.trim(),
            controls_version: state.control?.controls?.version,
          },
          submit,
          () => modal.close(),
        );
      });
    },
  );
}
function reliabilityCard(state) {
  const report = state.reliability;
  const box = panel(
    'Qualification progress',
    'Recorded proof and reviewed trials. Authority changes require a separate human decision.',
    badge(report?.qualification?.decision || 'unverified'),
  );
  if (!report?.qualification) {
    box.append(
      empty(
        'Qualification report unavailable',
        'Refresh the trusted local state before assessing progress.',
      ),
    );
    return box;
  }
  const qualification = report.qualification;
  const body = node('div', 'mc-panel-body');
  const tiles = node('div', 'mc-qualification-metrics');
  const eligible = Number(qualification.eligible_tasks) || 0;
  const required = Number(qualification.required_tasks) || 0;
  const repos = list(qualification.repositories);
  const requiredRepos = Number(qualification.required_repositories) || 0;
  for (const [label, value] of [
    ['Eligible supervised tasks', eligible + ' / ' + required],
    ['Repositories represented', repos.length + ' / ' + requiredRepos],
    ['Valid local pilot proofs', report.pilot?.valid_proof_trials ?? 'Unverified'],
  ]) {
    add(tiles, add(node('div'), node('span', 'mc-metric-label', label), node('strong', '', value)));
  }
  body.append(tiles);
  if (report.at)
    body.append(
      node(
        'p',
        'mc-hint',
        'Checked ' +
          date(report.at) +
          (report.expires ? ' · Refresh assessment by ' + date(report.expires) : ''),
      ),
    );
  if (required > 0) {
    const progress = node('progress', 'mc-qualification-progress');
    progress.max = required;
    progress.value = Math.min(eligible, required);
    progress.setAttribute('aria-label', 'Eligible supervised task progress');
    progress.setAttribute('aria-valuetext', eligible + ' of ' + required + ' reviewed supervised tasks');
    body.append(progress);
  }
  const scenarios = node('div', 'mc-qualification-scenarios');
  const complete = new Set(list(qualification.scenarios));
  const names = {
    rejection: 'Rejection',
    cancellation: 'Cancellation',
    'stale-approval': 'Stale approval',
    'recovery-rehearsal': 'Recovery rehearsal',
  };
  [...new Set([...complete, ...list(qualification.missing_scenarios)])].forEach((value) =>
    add(
      scenarios,
      add(
        node('span', 'mc-scenario' + (complete.has(value) ? ' complete' : '')),
        node('span', '', complete.has(value) ? '✓' : '○'),
        node('span', '', names[value] || value),
      ),
    ),
  );
  body.append(scenarios);
  add(
    body,
    node(
      'p',
      'mc-hint',
      'Local fixture pilots have ' +
        text(report.pilot?.qualification_credit) +
        ' qualification credit. Registered trial count is ' +
        text(qualification.registered_trials) +
        '. Evidence integrity and distinct reviewed tasks determine eligibility.',
    ),
  );
  if (report.automatic_promotion === false)
    body.append(
      node(
        'p',
        'mc-preset-note',
        'Automatic promotion is disabled. Passing these criteria does not change permissions.',
      ),
    );
  const findings = [...list(qualification.failures), ...list(qualification.warnings)];
  if (findings.length) {
    const details = node('details', 'mc-qualification-findings');
    add(details, node('summary', '', findings.length + ' recorded qualification findings'));
    const ul = node('ul', 'mc-blocker-list');
    findings.forEach((item) =>
      ul.append(node('li', '', typeof item === 'string' ? item : JSON.stringify(item))),
    );
    details.append(ul);
    body.append(details);
  }
  if (qualification.comparison && Object.keys(qualification.comparison).length) {
    const details = node('details', 'mc-qualification-findings');
    add(details, node('summary', '', 'Manual comparison evidence'), factTree(qualification.comparison));
    body.append(details);
  }
  box.append(body);
  return box;
}
export function collectorRows(collectors = {}) {
  const names = {
    catalog: 'Project catalog', heartbeat: 'Heartbeat', links: 'Connections',
    mitigations: 'Mitigations', observer: 'Observer', sampler: 'Sampler',
  };
  return Object.entries(collectors).map(([key, row]) => {
    const status = row.failure ? 'Stopped · ' + row.failure : row.overdue ? 'Overdue'
      : row.runs ? 'Running' : 'Starting';
    return [names[key] || key, status + ' · ' + row.runs + ' cycles · ' + row.missed + ' late'];
  });
}

function renderSettings(container, state) {
  const control = state.control || {};
  const controls = control.controls || {};
  add(
    container,
    heading('Operator controls', ''),
  );
  const diagnostics = node('section', 'mc-diagnostics');
  if (state.diagnostics) {
    const report = state.diagnostics;
    const health = panel(
      'Collection health',
      'Times show the last successful read. Durations cover overview construction, fleet refresh and signal processing.',
      badge(report.alerts.length ? 'Check collectors' : 'No alerts'),
    );
    const body = node('div', 'mc-panel-body');
    for (const [key, name] of [
      ['console', 'Console'],
      ['sampler', 'Five-minute sampler'],
      ['observer', 'Five-second observer'],
    ]) {
      const row = report[key];
      const facts = [
        row.state,
        row.last_success ? date(row.last_success) : 'No success recorded',
        row.age_seconds == null ? 'No sample' : row.age_seconds + 's old',
        row.duration_ms == null ? 'No duration' : row.duration_ms + ' ms',
        row.failures + ' failures',
      ];
      if (row.overdue?.length) facts.push('Overdue · ' + row.overdue.join(', '));
      if (row.last_failure) facts.push('Last failure · ' + date(row.last_failure));
      if (row.transport) facts.push('Receiver · ' + row.transport);
      body.append(pairs([[name, row.state === 'disabled' ? 'Off' : facts.join(' · ')]]));
    }
    const loops = collectorRows(report.collectors);
    if (loops.length) {
      const details = node('details');
      details.open = report.alerts.length > 0;
      add(details, node('summary', '', 'Background collectors'), pairs(loops));
      body.append(details);
    }
    health.append(body);
    diagnostics.append(health);
  }
  diagnostics.append(reliabilityCard(state));
  const grid = node('div', 'mc-settings-grid');
  const identity = panel('Operator record', 'The local API records the actor for every decision.');
  add(identity, add(node('div', 'mc-panel-body'), actorInput(state)));

  const capabilities = panel('Execution boundaries', 'Current capabilities reported by the runtime.');
  add(capabilities, add(node('div', 'mc-panel-body'), factTree(control.capabilities || {})));

  const pause = panel('Pause scheduling');
  const body = node('form', 'mc-panel-body');
  const repo = select([
    ['*', 'All projects'],
    ...projectRows(state).map((row) => [row.repository || row.id, row.repository || row.id]),
  ]);
  const role = select([['*', 'All roles'], ...roles.map((value) => [value, roleNames[value]])]);
  const pauseButton = node('button', 'btn primary', 'Pause selected scope');
  pauseButton.type = 'submit';
  const scope = node('p', 'mc-pause-scope');
  scope.setAttribute('aria-live', 'polite');
  const describeScope = () => {
    const who = role.value === '*' ? 'all roles' : roleNames[role.value];
    const where = repo.value === '*' ? 'all local projects' : repo.value;
    scope.textContent = 'Pause ' + who + ' across ' + where + '.';
  };
  repo.addEventListener('change', describeScope);
  role.addEventListener('change', describeScope);
  describeScope();
  add(body, field('Project', repo), field('Role', role), scope, pauseButton);
  body.addEventListener('submit', (event) => {
    event.preventDefault();
    mutate(state, { action: 'pause', repository: repo.value, role: role.value }, pauseButton);
  });
  pause.append(body);

  const active = panel('Active pauses');
  const pauses = list(controls.pauses);
  if (!pauses.length)
    active.append(add(node('div', 'mc-panel-body'), node('p', 'muted', 'No local pauses recorded.')));
  pauses.forEach((item) => {
    const row = node('div', 'mc-pause-row');
    add(
      row,
      add(
        node('div'),
        node('strong', '', item.repository === '*' ? 'All projects' : item.repository),
        node('p', 'mc-hint', item.role === '*' ? 'All roles' : roleNames[item.role] || item.role),
      ),
      button(
        'Resume',
        (event) =>
          mutate(
            state,
            {
              action: 'resume',
              repository: item.repository,
              role: item.role,
              controls_version: controls.version,
            },
            event.currentTarget,
          ),
        'btn',
      ),
    );
    active.append(row);
  });

  const emergency = panel(
    'Emergency stop',
    'All local missions',
    controls.emergency_stop ? badge('active') : null,
  );
  const stopBody = node('form', 'mc-panel-body');
  const reason = node('textarea', 'mc-input');
  reason.required = true;
  reason.maxLength = 1000;
  reason.placeholder = 'Record the incident or reason for stopping.';
  const stop = node('button', 'btn mc-danger', 'Stop all local missions');
  stop.type = 'submit';
  stop.disabled = Boolean(controls.emergency_stop);
  add(
    stopBody,
    node(
      'p',
      'mc-hint',
      'This records the runtime stop. Remote workers and production services require their own verified recovery procedure.',
    ),
    field('Reason', reason),
    stop,
  );
  stopBody.addEventListener('submit', (event) => {
    event.preventDefault();
    mutate(state, { action: 'emergency-stop', reason: reason.value.trim() }, stop);
  });
  emergency.append(stopBody);

  const recovery = panel('Recovery & expiry', 'Use recorded state to decide when local work may resume.');
  if (controls.emergency_stop)
    recovery.append(
      add(
        node('div', 'mc-panel-body'),
        button('Review and reset emergency stop', () => resetStop(state), 'btn'),
      ),
    );
  add(
    recovery,
    add(
      node('div', 'mc-panel-body'),
      pairs([
        ['Control version', controls.version],
        ['Mission count', control.mission_count ?? list(control.missions).length],
        [
          'Automatic execution',
          control.capabilities?.automatic_execution === false
            ? 'Disabled'
            : text(control.capabilities?.automatic_execution),
        ],
        ['Worker qualification', control.capabilities?.worker?.qualification],
      ]),
      node(
        'p',
        'mc-hint',
        'Expired approvals need a fresh mission decision. Changed scopes and budgets revoke stale authority. Review incident evidence before resuming a paused scope.',
      ),
    ),
  );
  emergency.classList.add('mc-stop-panel');
  const runtime = node('div', 'mc-settings-grid');
  const work = add(node('div'), pause, pauses.length ? active : null);
  const safety = add(node('div'), emergency, controls.emergency_stop ? recovery :
    add(node('details', 'mission-disclosure'), node('summary', '', 'Recovery & expiry'), recovery));
  if (controls.emergency_stop) add(grid, safety, work);
  else add(grid, work, safety);
  add(runtime, identity, capabilities);
  const health = add(node('details', 'mission-disclosure'), node('summary', '', 'Health & qualification'), diagnostics);
  health.open = Boolean(state.diagnostics?.alerts?.length);
  add(container, grid, health, add(node('details', 'mission-disclosure'), node('summary', '', 'Operator & permissions'), runtime));
}

export { renderSettings };
