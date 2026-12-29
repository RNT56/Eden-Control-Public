import {
  roleNames,
  local,
  E,
  list,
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
  mutate,
  dialog,
  createMission,
  factTree
} from './operator-ui.js';
import { renderSettings } from './controls-page.js';
import { renderProjects } from './project-page.js';

function rehearsalTemplate(state) {
  return state.rehearsal?.create_payload || null;
}
function isRehearsal(state, mission) {
  const template = rehearsalTemplate(state);
  if (!template || repository(mission) !== template.repository || mission.objective !== template.objective)
    return false;
  if (mission.preset && state.rehearsal.fixture && mission.preset !== state.rehearsal.fixture) return false;
  return true;
}
function prepareRehearsal(state, source) {
  return mutate(state, { action: 'create-rehearsal' }, source, (response) => {
    local.mission = response.result?.mission_id || response.result?.id || null;
    local.role = 'architect';
  });
}
function rehearsalBanner(state) {
  const template = rehearsalTemplate(state);
  if (!template) {
    if (!state.rehearsal) return null;
    const unavailable = node('details', 'mc-preset-status');
    return add(
      unavailable,
      add(node('summary'), node('strong', '', 'Sample supervised rehearsal'), badge('blocked')),
      node(
        'p',
        'mc-hint',
        state.rehearsal.reason || 'A current protected fixture is required before preparing this mission.',
      ),
    );
  }
  const box = node('section', 'mc-rehearsal-banner');
  const copy = add(
    node('div'),
    node('div', 'eyebrow', 'PROTECTED LOCAL PRESET'),
    node('h2', '', 'Sample supervised rehearsal'),
    node(
      'p',
      'mc-subtitle',
      'Use the fixed Sample fixture to rehearse all four roles. Approve and run each stage separately.',
    ),
  );
  add(
    box,
    copy,
    button(
      'Prepare Sample rehearsal',
      (event) => prepareRehearsal(state, event.currentTarget),
      'btn primary',
    ),
  );
  return box;
}
function runRehearsal(state, mission, stage, source) {
  return mutate(
    state,
    {
      action: 'run-rehearsal-stage',
      mission_id: mission.id,
      expected_version: mission.version,
      role: stage.role,
    },
    source,
    (response) => {
      local.rehearsals.set(mission.id + '/' + stage.role, { at: Date.now(), result: response.result });
    },
  );
}
function budgetEditor(state, mission, stage) {
  const budget = stage.budget || {};
  const form = node('form', 'mc-budget-form');
  const specs = [
    ['max_cost_cents', 'Cost ceiling · cents', 1],
    ['max_seconds', 'Time ceiling · seconds', 1],
    ['max_actions', 'Action ceiling', 1],
    ['max_tokens', 'Token ceiling', 1],
  ];
  const fields = {};
  const grid = node('div', 'mc-budget-grid');
  for (const [key, label, step] of specs) {
    const control = input('number', budget[key] ?? '', {
      min: key === 'max_seconds' || key === 'max_actions' ? '1' : '0',
      step: String(step),
      required: true,
      inputMode: 'numeric',
    });
    fields[key] = control;
    grid.append(field(label, control));
  }
  const immutable = ['completed', 'failed'].includes(stage.status) || isRehearsal(state, mission);
  if (immutable)
    Object.values(fields).forEach((item) => {
      item.disabled = true;
    });
  const save = node('button', 'btn', immutable ? 'Protected budget' : 'Save role budget');
  save.type = 'submit';
  save.disabled = immutable;
  add(
    form,
    grid,
    node(
      'p',
      'mc-hint',
      isRehearsal(state, mission)
        ? 'The reviewed rehearsal uses fixed scopes and limits. Create a separate mission for custom planning.'
        : 'Changing a budget invalidates the stage approval. Paid work requires an approved nonzero cost limit.',
    ),
    save,
  );
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const changed = Object.fromEntries(
      Object.entries(fields).map(([key, control]) => [key, Number(control.value)]),
    );
    mutate(
      state,
      {
        action: 'set-budget',
        mission_id: mission.id,
        role: stage.role,
        budget: changed,
        expected_version: mission.version,
      },
      save,
    );
  });
  return form;
}
function dryRun(state, mission, stage) {
  return button(
    'Preview impact',
    async (event) => {
      const target = event.currentTarget;
      target.disabled = true;
      try {
        const result = await E().api.action({
          action: 'dry-run',
          mission_id: mission.id,
          role: stage.role,
        });
        if (result?.ok === false) throw new Error(result.error || result.message || result.status);
        local.dryRuns.set(mission.id + '/' + stage.role, {
          version: mission.version,
          result: result.result,
          at: Date.now(),
        });
        await E().refresh();
      } catch (error) {
        E().toast(error.message || 'Impact preview unavailable.', 'error');
      } finally {
        if (target.isConnected) target.disabled = false;
      }
    },
    'btn',
  );
}
function editScope(state, mission, stage) {
  dialog(
    'Edit ' + (roleNames[stage.role] || stage.role) + ' scope',
    'A scope change revokes prior stage approvals.',
    (body, form, submit, modal) => {
      const scope = node('textarea', 'mc-input mc-textarea');
      scope.required = true;
      scope.maxLength = 4000;
      scope.value = stage.scope || '';
      add(body, add(node('details', 'scope-history'), node('summary', '', 'Current scope'),
        node('p', 'mc-hint', stage.scope || 'No scope recorded.')), field('Proposed scope', scope));
      submit.textContent = 'Save scope';
      form.addEventListener('submit', (event) => {
        event.preventDefault();
        mutate(
          state,
          {
            action: 'set-scope',
            mission_id: mission.id,
            role: stage.role,
            expected_version: mission.version,
            scope: scope.value.trim(),
          },
          submit,
          () => modal.close(),
        );
      });
    },
  );
}
function recordStage(state, mission, stage) {
  dialog(
    'Record local stage result',
    repository(mission) + ' · ' + (roleNames[stage.role] || stage.role) + ' · No worker will start.',
    (body, form, submit, modal) => {
      const outcome = select([
        ['completed', 'Completed'],
        ['failed', 'Failed'],
      ]);
      const summary = node('textarea', 'mc-input mc-textarea');
      summary.required = true;
      summary.maxLength = 4000;
      const proof = node('textarea', 'mc-input mono');
      proof.placeholder = 'One SHA-256 evidence digest per line';
      const fields = {};
      const grid = node('div', 'mc-budget-grid');
      for (const [key, label] of [
        ['cost_cents', 'Cost · cents'],
        ['seconds', 'Elapsed · seconds'],
        ['actions', 'Actions used'],
        ['tokens', 'Tokens used'],
      ]) {
        fields[key] = input('number', '', { min: '0', step: '1', required: true });
        grid.append(field(label, fields[key]));
      }
      add(
        body,
        field('Outcome', outcome),
        field('Result and remaining uncertainty', summary),
        node('p', 'mc-hint', 'Measured usage · Enter 0 for unused resources.'),
        grid,
        field('Evidence digests', proof, 'Optional · One 64-character lowercase SHA-256 digest per line.'),
      );
      submit.textContent = 'Record result';
      form.addEventListener('submit', (event) => {
        event.preventDefault();
        const evidence = proof.value.split(/\s+/).filter(Boolean);
        if (evidence.some((value) => !/^\b[a-f0-9]{64}\b$/.test(value))) {
          proof.setCustomValidity('Use one complete lowercase SHA-256 digest per line.');
          proof.reportValidity();
          return;
        }
        proof.setCustomValidity('');
        mutate(
          state,
          {
            action: 'record-stage',
            mission_id: mission.id,
            role: stage.role,
            expected_version: mission.version,
            outcome: outcome.value,
            summary: summary.value.trim(),
            evidence,
            usage: Object.fromEntries(
              Object.entries(fields).map(([key, item]) => [key, Number(item.value)]),
            ),
          },
          submit,
          () => modal.close(),
        );
      });
      proof.addEventListener('input', () => proof.setCustomValidity(''));
    },
  );
}
function renderStage(state, mission, stage, target) {
  const status = stage.effective_status || stage.status;
  const preset = isRehearsal(state, mission);
  const overview = node('section', 'mc-current-stage');
  overview.setAttribute('aria-label', roleNames[stage.role] || stage.role);
  const inside = node('div', 'mc-panel-body');
  const facts = add(
    node('details', 'mission-disclosure'),
    node('summary', '', 'Approval details'),
    pairs([
      ['Mission', mission.id],
      ['Mission version', mission.version],
      ['Execution', state.control?.capabilities?.automatic_execution === false ? 'Supervised' : 'Check controls'],
      [
        'Approval',
        stage.approval?.revoked_at
          ? 'Revoked · ' + stage.approval.actor
          : stage.approval?.actor || 'Awaiting operator',
      ],
      ['Expiry', date(stage.approval?.expires_at || mission.expires_at)],
      ['Approval digest', short(stage.approval_digest)],
    ]),
  );
  const buttons = node('div', 'mc-inline-actions');
  buttons.append(dryRun(state, mission, stage));
  if (stage.status === 'proposed' && stage.approval_digest) {
    buttons.append(
      button(
        'Approve this stage',
        (event) =>
          mutate(
            state,
            {
              action: 'approve-stage',
              mission_id: mission.id,
              role: stage.role,
              expected_version: mission.version,
              approval_digest: stage.approval_digest,
            },
            event.currentTarget,
          ),
        'btn primary',
        /paused|expired|emergency|waiting/.test(status) || (preset && mission.rehearsal_eligible !== true),
      ),
    );
  }
  if (!preset && stage.status === 'in-progress')
    buttons.append(button('Record stage result', () => recordStage(state, mission, stage), 'btn primary'));
  buttons.append(
    button(
      'Edit scope',
      () => editScope(state, mission, stage),
      'btn',
      ['completed', 'failed'].includes(stage.status) || preset,
    ),
  );
  if (preset)
    buttons.append(
      button(
        'Run reviewed ' + (roleNames[stage.role] || stage.role).toLowerCase(),
        (event) => runRehearsal(state, mission, stage, event.currentTarget),
        'btn primary',
        status !== 'approved' || mission.rehearsal_eligible !== true,
      ),
    );
  if (!preset && stage.status === 'approved')
    buttons.append(
      button(
        'Record local start',
        (event) =>
          mutate(
            state,
            {
              action: 'start-stage',
              mission_id: mission.id,
              role: stage.role,
              expected_version: mission.version,
            },
            event.currentTarget,
          ),
        'btn',
        status !== 'approved',
      ),
    );
  const pauses = list(state.control?.controls?.pauses);
  const paused = pauses.some(
    (row) =>
      (row.repository === '*' || row.repository === repository(mission)) &&
      (row.role === '*' || row.role === stage.role),
  );
  const directPause = pauses.some(
    (row) => row.repository === repository(mission) && row.role === stage.role,
  );
  const pauseAction = paused && !directPause
    ? button('View broader pause', () => E().navigate('settings'))
    : button(
      paused ? 'Resume role' : 'Pause role',
      (event) =>
        mutate(
          state,
          {
            action: paused ? 'resume' : 'pause',
            repository: repository(mission),
            role: stage.role,
            ...(paused ? { controls_version: state.control?.controls?.version } : {}),
          },
          event.currentTarget,
        ),
      'btn',
    );
  const statusText = status.replaceAll('-', ' ');
  const current = add(node('div', 'mission-status'), node('span', 'mc-hint',
    statusText[0].toUpperCase() + statusText.slice(1)), pauseAction);
  add(inside, current, node('p', 'mc-stage-scope', stage.scope || 'No scope recorded.'));
  if (stage.approval?.expires_at || mission.expires_at || stage.approval?.revoked_at)
    inside.append(node('p', 'mc-hint', stage.approval?.revoked_at
      ? 'Approval revoked'
      : 'Expires ' + date(stage.approval?.expires_at || mission.expires_at)));
  if (stage.status === 'proposed') facts.open = true;
  if (preset)
    inside.append(
      node(
        'p',
        'mc-preset-note',
        mission.rehearsal_eligible === true
          ? 'Reviewed Sample fixture · this stage runs only after its current human approval.'
          : 'The runtime has not qualified this mission against the current protected fixture. Prepare a fresh preset or refresh its eligibility.',
      ),
    );
  const primary = buttons.querySelector('.primary:not(:disabled)');
  if (primary) buttons.append(primary);
  add(inside, buttons, facts);
  overview.append(inside);
  target.append(overview);
  const budget = node('details', 'mission-disclosure');
  add(budget, node('summary', '', 'Role budget'), budgetEditor(state, mission, stage));
  target.append(budget);
  const preview = local.dryRuns.get(mission.id + '/' + stage.role);
  if (preview) {
    const stale = preview.version !== mission.version;
    const box = panel(
      'Impact preview',
      stale
        ? 'This preview predates the current mission version. Preview again before deciding.'
        : 'A local planning result. No worker was started.',
      stale ? badge('stale') : node('span', 'mc-hint', new Date(preview.at).toLocaleTimeString()),
    );
    const details = node('details', 'mc-impact-details');
    details.open = !stale;
    add(
      details,
      node('summary', '', stale ? 'Inspect previous preview' : 'Inspect permissions, costs and recovery'),
      add(node('div', 'mc-panel-body'), factTree(preview.result)),
    );
    box.append(details);
    target.append(box);
  }
  if (stage.report) {
    const report = panel(
      'Stage report',
      preset
        ? 'Measured outcome from the supervised local rehearsal.'
        : 'Recorded local work and evidence references.',
    );
    add(report, add(node('div', 'mc-panel-body'), factTree(stage.report)));
    target.append(report);
  }
  const rehearsal = local.rehearsals.get(mission.id + '/' + stage.role);
  if (rehearsal) {
    const value = rehearsal.result || {};
    const execution = value.execution || {};
    const job = value.result || {};
    const result = panel(
      'Rehearsal result',
      'Actual response from the protected stage runner.',
      node('span', 'mc-hint', new Date(rehearsal.at).toLocaleTimeString()),
    );
    const body = node('div', 'mc-panel-body');
    const rows = [
      ['Outcome', execution.status || value.status],
      ['Elapsed time', execution.elapsed_seconds == null ? 'Unverified' : execution.elapsed_seconds + ' s'],
      ['Fixed commands', execution.command_count],
      ['Cleanup', execution.temporary_cleanup],
      ['Promotion credit', value.promotion_credit === false ? '0' : value.promotion_credit],
    ];
    if (job.candidate) rows.push(['Candidate revision', short(job.candidate)]);
    if (job.positive) rows.push(['Positive control', job.positive]);
    if (job.negative) rows.push(['Negative control', job.negative]);
    if (job.verdict) rows.push(['Scope verdict', job.verdict]);
    if (value.proof) rows.push(['Receipt digest', short(value.proof)]);
    body.append(pairs(rows));
    if (job.browser_tests_rerun === false)
      body.append(
        node(
          'p',
          'mc-hint',
          'This stage rechecked retained browser proof. It did not rerun the browser tests.',
        ),
      );
    const details = node('details', 'mc-qualification-findings');
    add(details, node('summary', '', 'Inspect execution receipt and job evidence'), factTree(value));
    body.append(details);
    result.append(body);
    target.append(result);
  }
}
function renderMissions(container, state) {
  const control = state.control || {};
  const missions = list(control.missions);
  const toolbar = button('+ New mission', () => createMission(state), missions.length ? 'btn' : 'btn primary');
  const preset = rehearsalBanner(state);
  const title = heading('Mission control', '', [toolbar]);
  if (missions.length) title.classList.add('mission-heading');
  container.append(title);
  if (control.controls?.emergency_stop)
    container.append(button('Emergency stop active · Review controls', () => E().navigate('settings'), 'btn danger'));
  if (!missions.length) {
    add(container, node('p', 'muted', 'No missions yet.'), preset);
    return;
  }
  const layout = node('div', 'mc-mission-layout');
  const sidebar = node('aside', 'mc-mission-sidebar');
  const rail = node('div', 'mc-mission-rail');
  const detail = node('div', 'mc-mission-detail');
  const items = new Map();
  const selected = missions.find((mission) => mission.id === local.mission) || missions[0];
  local.mission = selected.id;
  if (missions.length > 1) {
    sidebar.append(rail);
    for (const mission of missions) {
      const item = button('', () => {
        local.mission = mission.id;
        local.role = null;
        selectMission(mission);
      }, 'mc-mission-card');
      add(item, node('span', 'mc-hint', repository(mission)),
        node('strong', 'mc-mission-objective', mission.objective || mission.id));
      items.set(mission.id, item);
      rail.append(item);
    }
    layout.append(sidebar);
  } else layout.classList.add('single');
  function selectMission(mission) {
    for (const [id, item] of items) {
      item.classList.toggle('selected', id === mission.id);
      item.setAttribute('aria-pressed', String(id === mission.id));
    }
    detail.replaceChildren();
    missionDetail(state, mission, detail);
  }
  selectMission(selected);
  layout.append(detail);
  if (preset) {
    // The local rehearsal is secondary to the selected mission.
    const extra = node('div', 'mc-mission-extra');
    extra.append(rehearsalTemplate(state)
      ? add(node('details', 'mission-disclosure'), node('summary', '', 'Local rehearsal'), preset)
      : preset);
    layout.append(extra);
  }
  container.append(layout);
}

function missionDetail(state, selected, detail) {
  const title = node('div', 'mc-selected-heading');
  add(
    title,
    node('div', 'eyebrow', repository(selected)),
    node('h2', '', selected.objective || selected.id),
  );
  if (selected.evidence_binding)
    title.append(
      button(
        'Open mission evidence',
        () => {
          location.hash = 'evidence?mission=' + encodeURIComponent(selected.id);
        },
        'btn',
      ),
    );
  detail.append(title);
  const tabs = node('div', 'mc-role-tabs');
  tabs.setAttribute('role', 'group');
  tabs.setAttribute('aria-label', 'Mission stages');
  const stages = list(selected.stages);
  const stage = stages.find((item) => item.role === local.role)
    || stages.find((item) => ['in-progress', 'approved', 'proposed'].includes(item.status)) || stages[0];
  if (stage) local.role = stage.role;
  const content = node('div', 'mc-stage-content');
  for (const item of stages) {
    const tab = button(
      '',
      () => {
        // Keep the focused button mounted across stage changes.
        tab.focus({ preventScroll: true });
        if (tab.getAttribute('aria-pressed') === 'true') return;
        local.role = item.role;
        for (const button of tabs.children) {
          button.classList.toggle('active', button === tab);
          button.setAttribute('aria-pressed', String(button === tab));
        }
        content.replaceChildren();
        renderStage(state, selected, item, content);
      },
      'mc-role-tab' + (stage?.role === item.role ? ' active' : ''),
    );
    tab.setAttribute('aria-pressed', String(stage?.role === item.role));
    const name = roleNames[item.role] || item.role;
    const stateLabel = (item.effective_status || item.status || 'unknown').replaceAll('-', ' ');
    tab.title = stateLabel;
    tab.setAttribute('aria-label', name + ', ' + stateLabel);
    tab.textContent = name;
    if (item.status === 'completed') tab.prepend('✓ ');
    tabs.append(tab);
  }
  detail.append(tabs, content);
  if (stage) renderStage(state, selected, stage, content);
  else
    content.append(
      empty('Stages unavailable', 'Refresh the runtime snapshot before recording further actions.'),
    );
}

E().register('missions', { render: renderMissions });
E().register('projects', { render: renderProjects });
E().register('settings', { render: renderSettings });
