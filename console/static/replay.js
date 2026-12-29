(() => {
  'use strict';
  const escape = (value) =>
    String(value ?? '').replace(
      /[&<>"']/g,
      (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char],
    );
  const short = (value) => (value ? String(value).slice(0, 10) : 'Unavailable');
  const number = (value) =>
    Number.isFinite(Number(value)) && value !== null && value !== ''
      ? new Intl.NumberFormat('en-GB', { maximumFractionDigits: 2 }).format(value)
      : '—';
  const date = (value) => {
    if (!value) return 'Time unavailable';
    const parsed = new Date(typeof value === 'number' ? value * 1000 : value);
    return Number.isNaN(parsed.getTime())
      ? 'Time unavailable'
      : parsed.toLocaleString(undefined, {
          day: '2-digit',
          month: 'short',
          hour: '2-digit',
          minute: '2-digit',
          timeZoneName: 'short',
        });
  };
  const glyph = (name) =>
    ({
      play: '▶',
      pause: 'Ⅱ',
      back: '←',
      next: '→',
      check: '✓',
      close: '×',
      expand: '↗',
      minus: '−',
      plus: '+',
      download: '↓',
      code: '⌘',
      eye: '◉',
      copy: '⧉',
    })[name] || '•';
  function normalise(data) {
    const summary = data.summary || data.trial?.summary || data;
    const positive = data.positive || {};
    const negative = data.negative || {};
    const positiveIndex = positive.index || data.positive_index || positive.bundle || {};
    const negativeIndex = negative.index || data.negative_index || negative.bundle || {};
    const browser = positive.browser || data.browser || data.positive_browser || {};
    const filesSource = data.files || data.artifacts || [];
    const files = Array.isArray(filesSource)
      ? filesSource
      : Object.entries(filesSource).map(([name, value]) =>
          typeof value === 'object' ? { name, ...value } : { name, url: value },
        );
    return {
      raw: data,
      summary,
      positiveIndex,
      negativeIndex,
      browser,
      files,
      negativeBrowser: negative.browser || data.negative_browser || {},
    };
  }
  async function mount(container, state, signal) {
    let alive = true,
      timer = null,
      step = 0,
      tab = 'visual';
    let payload,
      model,
      selectedLog = 'index';
    container.innerHTML =
      '<div class="evidence-studio"><div class="es-loading"><span class="es-loading-orbit"></span><p>Opening the evidence collection…</p></div></div>';
    const cleanup = () => {
      signal?.removeEventListener('abort', cleanup);
      alive = false;
      clearInterval(timer);
    };
    signal?.addEventListener('abort', cleanup, { once: true });
    const fileUrl = (file) =>
      file?.url ||
      file?.href ||
      (window.Eden?.api?.file
        ? window.Eden.api.file(file?.name || file?.id)
        : '/api/evidence/file?name=' + encodeURIComponent(file?.name || file?.id || ''));
    const namedFile = (name, attempt = 'positive') =>
      model.files.find((file) => {
        const path = String(file.name || file.id || file.path || '');
        return (
          path.endsWith(name) &&
          (!file.attempt || file.attempt === attempt || file.attempt === model.summary[attempt]?.attempt) &&
          (!path.includes('negative') || attempt === 'negative')
        );
      });
    const status = (result, label) =>
      `<span class="es-status ${result === 'pass' || result === 'accept' || result === true ? 'is-pass' : result === 'fail' || result === 'reject' ? 'is-reject' : 'is-neutral'}"><i></i>${escape(label || result || 'unavailable')}</span>`;
    const steps = () => [
      { name: 'Base revision', label: short(model.summary.base),
        detail: 'The test starts from a fixed revision in a temporary Git repository.' },
      { name: 'Candidate change', label: short(model.summary.candidate),
        detail: 'Inspect the patch and the exact candidate revision used for both attempts.' },
      { name: 'Required checks', label: model.summary.positive?.decision || 'Unavailable',
        detail: 'Each observation records its result and the check that produced it.' },
      { name: 'Negative control', label: model.summary.negative?.decision || 'Unavailable',
        detail: 'A separate attempt deliberately checks for the wrong result.' },
      { name: 'Ledger review', label: model.raw.current_state || 'Unknown',
        detail: 'The ledger links each attempt to its evidence. This exercise cannot publish or deploy the candidate.' },
    ];
    function heading() {
      const summary = model.summary,
        positive = summary.positive || {},
        negative = summary.negative || {};
      const checks = positive.checks || model.positiveIndex.verdict?.checks || [];
      const passed = checks.filter((check) => check.result === 'pass').length;
      const binding = model.positiveIndex.verdict || {};
      const verified =
        model.raw.integrity?.verified === true ||
        model.raw.integrity?.status === 'verified' ||
        model.raw.verified === true;
      const revision = summary.candidate || binding.candidate;
      const index = namedFile('index.json');
      return `<div class="es-heading"><div><h1>Evidence studio</h1></div><div class="es-heading-actions">${status(positive.decision, positive.decision === 'accept' ? 'Candidate accepted' : positive.decision || 'Decision unavailable')}</div></div>
      <div class="es-run-strip"><details class="mission-disclosure es-summary"><summary>${escape(binding.project || 'Trial')} · ${number(passed)} of ${number(checks.length)} passed${model.raw.fresh === false ? ' · Evidence expired' : ''}</summary>
      <div class="es-run-info"><div class="es-run-name"><strong>${escape(binding.project || 'Project unavailable')}</strong><span>Local verification trial</span></div><div class="es-run-ref"><span>Candidate</span><code>${escape(short(summary.candidate || binding.candidate))}</code></div><div class="es-run-ref"><span>Base</span><code>${escape(short(summary.base || binding.base))}</code></div><div class="es-run-ref es-run-proof"><span>${verified ? 'Integrity checked' : 'Recorded evidence'}</span><code>${escape(short(positive.proof || binding.run))}</code></div></div>
      <div class="es-run-info"><div class="es-run-ref"><span>Positive attempt</span><code>${escape(short(positive.attempt))}</code></div>
      <div class="es-run-ref"><span>Negative attempt</span><code>${escape(short(negative.attempt))}</code></div>
      <div class="es-run-ref"><span>Negative control</span><strong>${escape(negative.decision || 'Unavailable')}</strong></div>
      <div class="es-run-ref"><span>Browser targets</span><strong>${number(model.browser.environments?.length)}</strong></div>
      <div class="es-run-ref"><span>Cleanup</span><strong>${positive.cleanup === 'confirmed' ? 'Confirmed' : 'Pending'}</strong></div></div>
      <div class="es-scope-note">Local verification · publication requires approval</div>
      <div class="es-run-actions">
        ${revision ? `<button type="button" class="btn es-copy-candidate" title="Copy the complete candidate revision">${glyph('copy')} Copy revision</button>` : ''}
        ${index ? `<a class="btn es-download-index" href="${escape(fileUrl(index))}" download>Download index ${glyph('download')}</a>` : ''}
        ${model.raw.events?.length ? `<button type="button" class="btn" data-es-events>${model.raw.events.length} coordinator events ${glyph('next')}</button>` : ''}
      </div></details></div>`;
    }
    function navigation() {
      const list = steps();
      return `<aside class="es-sequence" aria-label="Recorded sequence">
        <select class="es-step-picker" data-es-picker aria-label="Recorded step">
          ${list.map((item, index) => `<option value="${index}" ${index === step ? 'selected' : ''}>${index + 1} / ${list.length} · ${escape(item.name)}</option>`).join('')}
        </select>
        <div class="es-step-list">
          ${list.map((item, index) => `<button class="es-step ${index === step ? 'is-active' : ''}" data-es-step="${index}" aria-current="${index === step ? 'step' : 'false'}"><span class="es-step-node">${index + 1}</span><span><strong>${escape(item.name)}</strong></span></button>`).join('')}
        </div></aside>`;
    }
    function tabs() {
      return `<div class="es-view-tabs" role="tablist" aria-label="Evidence views">${[
        ['visual', 'Proof'],
        ['assertions', 'Assertions'],
        ['logs', 'Logs'],
        ['diff', 'Changes'],
      ]
        .map(
          ([id, label]) =>
            `<button role="tab" id="evidence-${id}" aria-controls="evidence-panel" tabindex="${tab === id ? 0 : -1}" aria-selected="${tab === id}" class="${tab === id ? 'is-active' : ''}" data-es-tab="${id}">${label}</button>`,
        )
        .join('')}</div>`;
    }
    function visual() {
      const item = steps()[step];
      const details = [model.summary.base, model.summary.candidate, model.summary.positive?.proof,
        model.summary.negative?.proof, model.raw.current_state];
      const panels = [
        () => '<div class="es-tab-intro"><h2>Reviewed scope</h2><p>' +
          (model.summary.patch?.paths || []).map((path) => escape(path)).join(', ') + '</p></div>',
        diff, assertions, negativePanel,
        () => '<div class="es-tab-intro"><h2>Coordinator events</h2><p>' +
          escape(model.raw.events?.length ?? 0) + ' events recorded</p><button class="btn" data-es-events>Review events</button></div>',
      ];
      return `<div class="es-event-detail"><span class="es-event-number">${String(step + 1).padStart(2, '0')}</span>
        <div><h2>${escape(item.name)}</h2><p>${escape(item.detail)}</p>
        <code style="overflow-wrap:anywhere">${escape(details[step] || 'Unavailable')}</code></div></div>${panels[step]()}`;
    }
    function assertionRows() {
      const observations = model.positiveIndex.observations || [];
      return observations.flatMap((observation) =>
        Object.entries(observation.assertions || {}).map(([id, result]) => ({
          id,
          result,
          target: observation.id,
          at: observation.at,
        })),
      );
    }
    function assertions() {
      const rows = assertionRows();
      return `<div class="es-tab-intro"><span class="eyebrow">Protected observer assertions</span><h2>Outcomes the verifier actually checked</h2><p>Each assertion comes from the collected observation. Missing evidence remains visible.</p></div><div class="es-assertion-list">${rows.length ? rows.map((row) => `<div class="es-assertion-row"><span class="es-assertion-check ${row.result ? 'is-pass' : 'is-reject'}">${row.result ? '✓' : '×'}</span><div><strong>${escape(row.id.replace(/-/g, ' '))}</strong><span>${escape(row.target)}</span></div><time>${escape(date(row.at))}</time>${status(row.result, row.result ? 'Passed' : 'Failed')}</div>`).join('') : '<p class="empty-state">Detailed assertion records are unavailable in this collection.</p>'}</div>`;
    }
    function negativePanel() {
      const negative = model.summary.negative || {},
        checks = negative.checks || model.negativeIndex.verdict?.checks || [];
      const browser = model.negativeBrowser;
      return `<div class="es-negative"><div class="es-negative-symbol">⊘</div><span class="eyebrow">A deliberate failure, independently collected</span><h2>The wrong result<br>stays rejected.</h2><p>The negative attempt carries its own evidence and decision. The accepted attempt cannot supply its evidence.</p>${status(negative.decision, negative.decision === 'reject' ? 'Negative control rejected' : negative.decision || 'Unavailable')}<div class="es-negative-checks">${checks.map((check) => `<div><span>${escape(check.id)}</span>${status(check.result, check.result)}</div>`).join('')}</div>${browser.error ? `<pre>${escape(browser.error)}</pre>` : ''}<div class="es-negative-foot"><span>Attempt <code>${escape(short(negative.attempt))}</code></span><span>Cleanup <strong>${escape(negative.cleanup || 'unavailable')}</strong></span></div></div>`;
    }
    function logs() {
      return `<div class="es-tab-intro"><span class="eyebrow">Raw, redacted records</span><h2>Inspect the observer output</h2><p>The viewer displays stored records. It never executes a downloaded artifact.</p></div><div class="es-log-tabs"><button data-es-log="negative" class="${selectedLog === 'negative' ? 'is-active' : ''}">Negative attempt</button><button data-es-log="api" class="${selectedLog === 'api' ? 'is-active' : ''}">Check output</button><button data-es-log="index" class="${selectedLog === 'index' ? 'is-active' : ''}">Evidence index</button><button data-es-log="events" class="${selectedLog === 'events' ? 'is-active' : ''}">Coordinator events</button></div><div class="es-log-window"><div><span><i></i><i></i><i></i></span><code>${escape(selectedLog === 'api' ? 'greeting.log' : selectedLog === 'index' ? 'index.json' : selectedLog === 'negative' ? 'negative / index.json' : selectedLog === 'events' ? 'coordinator events' : 'positive / index.json')}</code><button class="es-tool es-copy-log">Copy output</button></div><pre class="es-log-body" tabindex="0">Loading recorded output…</pre></div>`;
    }
    function diff() {
      const patch = model.summary.patch || {};
      return `<div class="es-tab-intro"><span class="eyebrow">The complete candidate scope</span><h2>A small, inspectable change</h2><p>${escape(patch.changed_lines ?? '—')} changed lines across ${escape(patch.paths?.length ?? '—')} paths. Publication mode is ${escape(patch.publication || 'unavailable')}.</p></div><div class="es-diff-paths">${(patch.paths || []).map((path) => `<span><i>◇</i><code>${escape(path)}</code></span>`).join('')}</div><div class="es-code-diff" tabindex="0">Loading the recorded patch…</div><div class="es-diff-note">${status('neutral', 'Human decision required')}This collection does not authorize a merge or a deployment.</div>`;
    }
    function transport() {
      return `<div class="es-transport"><button class="es-play ${timer ? 'is-playing' : ''}" aria-label="${timer ? 'Pause' : 'Play'} evidence sequence" data-es-play>${glyph(timer ? 'pause' : 'play')}</button><span class="es-transport-step">${String(step + 1).padStart(2, '0')}<small> / 05</small></span><input type="range" min="0" max="4" step="1" value="${step}" aria-label="Evidence sequence step" aria-valuetext="${escape(steps()[step].name)}" class="es-timeline-range"><button class="es-tool" data-es-prev aria-label="Previous recorded step">${glyph('back')}</button><button class="es-tool" data-es-next aria-label="Next recorded step">${glyph('next')}</button><span class="es-transport-label">${escape(steps()[step].label)}</span></div>`;
    }
    async function readText(file) {
      if (!file) return 'This artifact is unavailable in the recorded collection.';
      const response = await fetch(fileUrl(file), {
        credentials: 'same-origin',
        signal: signal && AbortSignal.any
          ? AbortSignal.any([signal, AbortSignal.timeout(15000)])
          : AbortSignal.timeout(15000),
      });
      if (!response.ok) throw Error('Evidence file unavailable (' + response.status + ')');
      return response.text();
    }
    async function fillAsync() {
      if (tab === 'logs') {
        const node = container.querySelector('.es-log-body');
        let text;
        try {
          if (selectedLog === 'negative')
            text = JSON.stringify(
              Object.keys(model.negativeBrowser).length ? model.negativeBrowser : model.negativeIndex,
              null,
              2,
            );
          else if (selectedLog === 'index') text = JSON.stringify(model.positiveIndex, null, 2);
          else if (selectedLog === 'events') text = JSON.stringify(model.raw.events || [], null, 2);
          else text = await readText(namedFile('greeting.log'));
          if (alive && node?.isConnected) node.textContent = text;
        } catch (error) {
          if (alive && node?.isConnected) node.textContent = error.message;
        }
      }
      if (tab === 'diff' || (tab === 'visual' && step === 1)) {
        const node = container.querySelector('.es-code-diff');
        try {
          const file = model.files.find((file) => /\.patch$|\.diff$/.test(file.name || file.path || ''));
          const text = await readText(file);
          if (alive && node?.isConnected)
            node.innerHTML = text
              .split('\n')
              .map(
                (line) =>
                  `<span class="${line.startsWith('+++') || line.startsWith('---') ? 'es-diff-file' : line.startsWith('+') ? 'es-diff-add' : line.startsWith('-') ? 'es-diff-remove' : line.startsWith('@@') ? 'es-diff-hunk' : ''}">${escape(line) || ' '}</span>`,
              )
              .join('');
        } catch (error) {
          if (alive && node?.isConnected) node.textContent = error.message;
        }
      }
    }
    function trialPicker() {
      const page = payload?.trial_page;
      if (!payload?.trials?.length && !page?.more && !page?.offset) return;
      const label = document.createElement('label');
      label.className = 'es-trial-picker';
      label.innerHTML = '<span class="sr-only">Verified trial</span>';
      const picker = document.createElement('select');
      for (const trial of payload.trials || []) {
        const name =
          'Trial ' + trial.trial.slice(0, 10) +
          ' · ' +
          trial.attempt.slice(0, 10) +
          (trial.fresh ? '' : ' · Expired');
        const option = new Option(name, trial.trial, false, trial.trial === payload.trial);
        option.title = trial.candidate;
        picker.add(option);
      }
      if (!payload.trials?.some((row) => row.trial === payload.trial)) picker.selectedIndex = -1;
      picker.onchange = () => {
        const trial = payload.trials.find((item) => item.trial === picker.value);
        if (trial)
          location.hash =
            'evidence?' + new URLSearchParams({
              trial: trial.trial,
              summary: trial.summary_digest,
              offset: String(page?.offset || 0),
            });
      };
      label.append(picker);
      const nav = document.createElement('div');
      nav.className = 'es-trial-navigation';
      for (const [title, delta] of [['Newer trials', -10], ['Older trials', 10]]) {
        if (delta < 0 ? !page?.offset : !page?.more) continue;
        const link = document.createElement('a');
        const query = new URLSearchParams(location.hash.split('?')[1] || '');
        query.set('offset', String(Math.max(0, page.offset + delta)));
        link.href = '#evidence?' + query;
        link.textContent = title;
        link.className = 'btn';
        nav.append(link);
      }
      const row = document.createElement('div');
      row.className = 'es-trial-row';
      row.append(label, nav);
      const summary = container.querySelector('.es-summary');
      if (summary && payload.trials?.length === 1 && !nav.childElementCount)
        summary.querySelector('summary').after(row);
      else if (summary) container.querySelector('.es-heading').after(row);
      else container.querySelector('.es-unavailable')?.prepend(row);
    }
    function render() {
      if (!alive) return;
      const detailsOpen = container.querySelector('.es-summary')?.open;
      const focused = container.contains(document.activeElement) && document.activeElement;
      const key = focused && [...focused.attributes].find((attr) => attr.name.startsWith('data-es-'));
      container.innerHTML = `<div class="evidence-studio">${heading()}<div class="es-workspace">${navigation()}<section class="es-main" aria-label="Evidence inspection">${tabs()}<div class="es-tab-content" id="evidence-panel" role="tabpanel" aria-labelledby="evidence-${tab}" tabindex="0">${tab === 'visual' ? visual() : tab === 'assertions' ? assertions() : tab === 'logs' ? logs() : diff()}</div>${transport()}</section></div><div class="es-integrity-footer"><span>◇ Private evidence · exact candidate binding</span><span>${escape(date(model.positiveIndex.verdict?.created || model.browser.finished))} · ${escape(model.summary.mode || 'Recorded trial')}</span><span>${number(model.summary.publications)} publications · ${number(model.summary.deployments)} deployments</span></div></div>`;
      trialPicker();
      if (detailsOpen) container.querySelector('.es-summary').open = true;
      bind();
      if (key) container.querySelector(`[${key.name}="${CSS.escape(key.value)}"]`)?.focus({ preventScroll: true });
      void fillAsync();
    }
    function move(next) {
      const focused = document.activeElement?.classList.contains('es-timeline-range');
      step = Math.max(0, Math.min(4, next));
      render();
      if (focused) container.querySelector('.es-timeline-range')?.focus({ preventScroll: true });
    }
    const clipboard = async (text) => {
      try {
        await navigator.clipboard.writeText(text);
        window.Eden?.toast?.('Copied to clipboard', 'success');
      } catch {
        window.Eden?.toast?.('Clipboard access is unavailable', 'warning');
      }
    };
    function bind() {
      container.querySelector('[data-es-picker]').onchange = event => move(Number(event.target.value));
      container
        .querySelectorAll('[data-es-step]')
        .forEach((button) => (button.onclick = () => move(Number(button.dataset.esStep))));
      container.querySelectorAll('[data-es-tab]').forEach(
        (button) =>
          (button.onclick = () => {
            tab = button.dataset.esTab;
            render();
          }),
      );
      container.querySelector('.es-view-tabs')?.addEventListener('keydown', (event) => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const tabs = [...container.querySelectorAll('[data-es-tab]')];
        const move = event.key === 'ArrowRight' ? 1 : -1;
        const index = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
          : (tabs.indexOf(event.target) + move + tabs.length) % tabs.length;
        tabs[index].focus();
        tabs[index].click();
      });
      container
        .querySelector('.es-timeline-range')
        ?.addEventListener('input', (event) => move(Number(event.target.value)));
      container.querySelector('[data-es-prev]')?.addEventListener('click', () => move(step - 1));
      container.querySelector('[data-es-next]')?.addEventListener('click', () => move(step + 1));
      container.querySelector('[data-es-play]')?.addEventListener('click', () => {
        if (timer) {
          clearInterval(timer);
          timer = null;
        } else {
          if (step === 4) step = 0;
          timer = setInterval(() => {
            if (!alive || step === 4) {
              clearInterval(timer);
              timer = null;
              render();
              return;
            }
            move(step + 1);
          }, 2800);
        }
        render();
      });
      container
        .querySelector('.es-copy-candidate')
        ?.addEventListener(
          'click',
          () => void clipboard(model.summary.candidate || model.positiveIndex.verdict?.candidate || ''),
        );
      container.querySelectorAll('[data-es-log]').forEach(
        (button) =>
          (button.onclick = () => {
            selectedLog = button.dataset.esLog;
            render();
          }),
      );
      container.querySelectorAll('[data-es-events]').forEach((button) => {
        button.addEventListener('click', () => {
          selectedLog = 'events';
          tab = 'logs';
          render();
          container.querySelector('[data-es-tab="logs"]').focus();
        });
      });
      container
        .querySelector('.es-copy-log')
        ?.addEventListener(
          'click',
          () => void clipboard(container.querySelector('.es-log-body')?.textContent || ''),
        );
    }
    try {
      const query = new URLSearchParams(location.hash.split('?')[1] || '');
      query.set('index', '1');
      payload = await window.Eden.api.evidence(query, signal);
      if (!alive) return cleanup;
      if (payload.available === false) throw Error(payload.error || 'Verified evidence is unavailable');
      model = normalise(payload);
      if (!Object.keys(model.positiveIndex).length) {
        const file = namedFile('index.json');
        if (file) {
          try {
            model.positiveIndex = JSON.parse(await readText(file));
          } catch {}
        }
      }
      render();
    } catch (error) {
      if (alive)
        container.innerHTML = `<div class="evidence-studio"><div class="es-unavailable"><span>◇</span><h1>Evidence collection unavailable</h1><p>${escape(error.message)}</p><p>Run <code>python3 -m pilot.run</code> in the project directory to generate a local example.</p><button class="btn es-retry">Try again</button></div></div>`;
      if (alive) trialPicker();
      container.querySelector('.es-retry')?.addEventListener('click', () => {
        cleanup();
        void mount(container, state, signal);
      });
    }
    return cleanup;
  }
  window.Eden.register('evidence', { render: mount });
})();
