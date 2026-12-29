import {
  local,
  E,
  list,
  text,
  date,
  short,
  node,
  add,
  badge,
  button,
  field,
  input,
  select,
  panel,
  empty,
  actorInput,
  mutate,
  dialog
} from './operator-ui.js';

function lessons(state, selected, detail, view) {
  const box = panel(
    'Project memory',
    'Accepting guidance resets outstanding approvals for its repository. Policy proposals require a separate policy change.',
    button('+ Propose a lesson', () => proposeLesson(state, selected)),
  );
  const query = input('search', view.query, {
    placeholder: 'Search lessons, authors or missions',
    maxLength: 160,
  });
  const status = select(
    [
      ['all', 'All decisions'],
      ['pending', 'Pending'],
      ['accepted', 'Accepted'],
      ['rejected', 'Declined'],
    ],
    view.status,
  );
  const scope = select(
    [
      ['one', 'This project'],
      ['all', 'All projects'],
    ],
    view.scope || 'one',
  );
  const summary = node('p', 'mc-hint');
  summary.setAttribute('role', 'status');
  const body = node('div', 'mc-lesson-list');
  add(
    box,
    add(
      node('div', 'pm-search'),
      field('Search memory', query),
      field('Search in', scope),
      field('Review status', status),
      summary,
    ),
    body,
  );
  detail.append(box);
  let timer, active;
  async function search() {
    active?.abort();
    const request = (active = new AbortController());
    const deadline = setTimeout(() => request.abort(), 15000);
    try {
      const page = await E().api.memory(
        {
          project: view.scope === 'all' ? 'all' : selected.id,
          status: view.status,
          q: view.query,
          offset: view.offset,
        },
        request.signal,
      );
      if (request !== active || !box.isConnected) return;
      if (!page.items.length && view.offset) {
        view.offset = 0;
        return search();
      }
      summary.textContent = page.total + ' matching ' + (page.total === 1 ? 'lesson' : 'lessons');
      body.replaceChildren();
      if (!page.items.length) {
        body.append(
          empty(
            view.query || view.status !== 'all' ? 'No matching lessons' : 'Memory starts with evidence',
            'Completed missions propose lessons automatically. You can also propose one from a reviewed task.',
          ),
        );
      }
      for (const lesson of page.items) {
        const item = node('article', 'mc-lesson');
        add(
          item,
          add(
            node('div', 'mc-row'),
            node('span', 'eyebrow', lesson.mission_id ? 'Mission proposal' : lesson.kind),
            badge(lesson.status),
          ),
          node('strong', 'pm-source', lesson.repository),
          node('p', '', lesson.text),
          node(
            'p',
            'mc-hint',
            'Proposed by ' + text(lesson.proposed_by) + ' · ' + date(lesson.proposed_at),
          ),
        );
        if (lesson.reviewed_at)
          item.append(
            node(
              'p',
              'mc-hint',
              'Reviewed by ' + text(lesson.reviewed_by) + ' · ' + date(lesson.reviewed_at),
            ),
          );
        if (lesson.mission_id) {
          const sources = add(
            node('details'),
            node('summary', 'pm-jump', 'Source mission · ' + short(lesson.mission_id)),
            node(
              'p',
              'mc-hint mono',
              list(lesson.evidence).join(' · ') || 'No evidence references recorded.',
            ),
            button('Open mission', () => {
              local.mission = lesson.mission_id;
              E().navigate('missions');
            }),
          );
          item.append(sources);
        }
        if (lesson.status === 'pending') {
          const decide = (decision, event) =>
            mutate(state, { action: 'review-lesson', lesson_id: lesson.id, decision }, event.currentTarget);
          item.append(
            add(
              node('div', 'mc-inline-actions'),
              button('Accept', (e) => decide('accept', e)),
              button('Decline', (e) => decide('reject', e)),
            ),
          );
        }
        body.append(item);
      }
      if (page.total > page.limit) {
        const move = (delta) => {
          view.offset += delta;
          search();
          query.focus();
        };
        body.append(
          add(
            node('div', 'pm-edge-group pm-edge'),
            button('Previous', () => move(-page.limit), 'btn', !view.offset),
            node(
              'span',
              '',
              String(view.offset + 1) + '–' + (view.offset + page.items.length) + ' of ' + page.total,
            ),
            button('Next', () => move(page.limit), 'btn', view.offset + page.limit >= page.total),
          ),
        );
      }
    } catch {
      if (request !== active || !box.isConnected) return;
      summary.textContent = 'Could not read memory.';
      body.replaceChildren(button('Try again', search));
    } finally {
      clearTimeout(deadline);
    }
  }
  function cancel() {
    clearTimeout(timer);
    const last = active;
    active = null;
    last?.abort();
  }
  query.oninput =
    status.onchange =
    scope.onchange =
      () => {
        view.scope = scope.value;
        cancel();
        view.query = query.value;
        view.status = status.value;
        view.offset = 0;
        summary.textContent = 'Searching…';
        body.replaceChildren();
        timer = setTimeout(search, 140);
      };
  search();
  return cancel;
}
function proposeLesson(state, project) {
  dialog(
    'Propose project guidance',
    'A proposal stays pending until an operator reviews it.',
    (body, form, submit, modal) => {
      const kind = select([
        ['memory', 'Project memory'],
        ['policy', 'Policy proposal'],
      ]);
      const copy = node('textarea', 'mc-input mc-textarea');
      copy.required = true;
      copy.maxLength = 4000;
      add(
        body,
        actorInput(state),
        field('Kind', kind),
        field(
          'Observation and evidence',
          copy,
          'Keep credentials, personal data and production records out of this note.',
        ),
      );
      submit.textContent = 'Save proposal';
      form.addEventListener('submit', (event) => {
        event.preventDefault();
        mutate(
          state,
          {
            action: 'propose-lesson',
            repository: project.repository || project.id,
            kind: kind.value,
            text: copy.value.trim(),
          },
          submit,
          () => modal.close(),
        );
      });
    },
  );
}

export { lessons };
