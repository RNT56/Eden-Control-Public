import {
  E,
  date,
  node,
  add,
  button,
  field,
  input,
  pairs,
  dialog
} from './operator-ui.js';

const siteLabels = { online: 'Online', offline: 'Offline', github: 'GitHub only', unknown: 'Unknown' };
function siteBadge(kind) {
  return node('span', 'pm-site-status pm-' + kind, siteLabels[kind]);
}
function availabilityReview(row, target, refresh) {
  const resolving = target === 'resolve';
  const action = resolving ? 'Resolve change' : target === 'offline' ? 'Take offline' : 'Bring online';
  const subject = row.repository.split('/').pop();
  dialog(action + ' · ' + subject, row.repository, (body, form, submit, modal) => {
    const cancel = form.querySelector('.mc-dialog-footer button');
    const progress = node(
      'p',
      'mc-hint',
      'Checking the current deployment with ' + row.site.provider + '…',
    );
    progress.setAttribute('role', 'status');
    const confirmation = input('text', '', { autocomplete: 'off', spellcheck: false, maxLength: 64 });
    let review,
      timer,
      busy = false;
    submit.disabled = true;
    submit.textContent = action;
    body.append(progress);
    function finish(message, ok = false) {
      clearInterval(timer);
      busy = false;
      progress.textContent = message;
      body.replaceChildren(progress);
      progress.className = ok ? 'pm-verified' : 'pm-warning';
      confirmation.disabled = true;
      submit.hidden = true;
      cancel.disabled = false;
      cancel.textContent = 'Close';
    }
    function discard() {
      if (review)
        E()
          .api.availability({ action: 'cancel', ticket: review.ticket })
          .catch(() => {});
      review = null;
    }
    modal.addEventListener('cancel', (e) => {
      if (busy) e.preventDefault();
    });
    modal.addEventListener('close', () => {
      clearInterval(timer);
      discard();
    });
    form.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (!review || busy || submit.disabled || submit.hidden || confirmation.value !== review.phrase)
        return;
      busy = true;
      clearInterval(timer);
      cancel.disabled = submit.disabled = confirmation.disabled = true;
      progress.textContent =
        'Approve with Touch ID. Eden will recheck the deployment and verify the result.';
      const ticket = review.ticket;
      review = null;
      try {
        const result = await E().api.availability({
          action: 'confirm',
          ticket,
          phrase: confirmation.value,
        });
        const ok = ['verified', 'reconciled'].includes(result.result);
        finish(
          result.result === 'reconciled' ? 'Inspection recorded. No change was sent.' : ok
            ? subject + ' is ' + target + '. Provider and public site verified.'
            : 'Could not verify the change. Inspect the provider before retrying.',
          ok,
        );
        refresh(result.site);
      } catch (error) {
        finish(
          error.status ? error.message : 'Connection interrupted. Check the provider before retrying.',
        );
        refresh();
      }
    });
    E()
      .api.availability(resolving ? { action: 'resolve', project: row.id } : { action: 'review', project: row.id, target })
      .then((plan) => {
        review = plan;
        if (!modal.open) {
          discard();
          return;
        }
        const until = Date.now() + plan.seconds * 1000;
        const phrase = field('Type ' + plan.phrase + ' to confirm', confirmation);
        const countdown = node('span', 'mc-hint');
        countdown.setAttribute('aria-live', 'off');
        progress.textContent = 'Touch ID required';
        const update = () => {
          const left = Math.ceil((until - Date.now()) / 1000);
          if (left <= 0) {
            discard();
            finish('Review expired. Close and review again.');
            return;
          }
          submit.disabled = confirmation.value !== plan.phrase;
          countdown.textContent = 'Review expires in ' + left + 's';
        };
        body.replaceChildren(
          pairs([
            ['Public site', plan.host],
            ['Provider', plan.provider],
            [resolving ? 'Requested → observed' : 'Change', siteLabels[plan.source] + ' → ' + siteLabels[plan.target]],
            ['Affected', plan.resources.join(', ')],
          ]),
          node('p', 'pm-warning', plan.impact),
          phrase,
          progress,
          countdown,
        );
        confirmation.oninput = update;
        timer = setInterval(update, 1000);
        update();
        confirmation.focus();
      })
      .catch((error) =>
        finish(error.status ? error.message : 'Could not check the provider. No change was sent.'),
      );
  });
}
function siteSummary(row, refresh) {
  const site = row.site;
  const summary = node('div', 'pm-hosting');
  const line = node('div', 'pm-site-line');
  if (site.host) {
    const domain = node('a', 'pm-domain', site.host);
    domain.href = 'https://' + site.host + '/';
    domain.target = '_blank';
    domain.rel = 'noopener noreferrer';
    line.prepend(domain);
  }
  const note =
    site.status === 'github'
      ? 'Public availability unverified'
      : site.reason + (site.checked_at ? ' · Checked ' + date(site.checked_at) : '');
  const info = add(node('div', 'pm-site-details'), line);
  const reading = node('details', 'site-reading');
  const title = add(node('summary'), siteBadge(site.status));
  add(reading, title, node('small', '', [site.provider, note].filter(Boolean).join(' · ')));
  line.append(reading);
  summary.append(info);
  if (site.journal_error) {
    info.append(node('p', 'pm-warning', 'Availability history unavailable. Check the local journal.'));
  } else if (site.outstanding) {
    info.append(node('p', 'pm-warning', 'Unconfirmed change to ' + site.outstanding + '. Inspect the provider before continuing.'));
    const resolve = button('Resolve change…', () => availabilityReview(row, 'resolve',
      (result) => refresh(row.id, result)), 'btn pm-switch');
    resolve.setAttribute('aria-label', resolve.textContent + ' ' + site.host);
    summary.append(resolve);
  } else if (site.host && ['online', 'offline'].includes(site.status)) {
    const down = site.status === 'online';
    const review = button(
      down ? 'Take offline…' : 'Bring online…',
      () => availabilityReview(row, down ? 'offline' : 'online', (result) => refresh(row.id, result)),
      'btn pm-switch',
    );
    review.title = 'Review the affected services before approving with Touch ID';
    review.setAttribute('aria-label', review.textContent + ' ' + site.host);
    if (down) review.classList.add('pm-take-offline');
    summary.append(review);
  }
  return summary;
}

export { siteLabels, siteBadge, siteSummary };
