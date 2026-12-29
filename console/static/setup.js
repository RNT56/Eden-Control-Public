// The operator reviews a session-bound plan before connecting or activating a host.
const h = (value) => window.Eden.escape(String(value ?? ''));
const panel =
  '<a href="https://hpanel.hostinger.com/vps" target="_blank" rel="noopener noreferrer">Open hPanel ↗</a>';
const cancel = '<button type="button" data-do="home">Back</button>';
const actions = (text, action, back = cancel) =>
  `<footer>${back}<button class="launch" ${action ? 'type="button" data-do="' + action + '"' : 'type="submit"'}>${h(text)}</button></footer>`;
const menu = (key, title, description) =>
  `<button type="button" data-do="${key}" class="setup-choice"><span>${title}</span><small>${description}</small><i aria-hidden="true">›</i></button>`;
const list = (rows) => '<dl class="setup-facts">' +
  rows.map(([name, value]) => `<dt>${h(name)}</dt><dd>${h(value)}</dd>`).join('') + '</dl>';
const progress = (steps, current) => '<ol class="setup-track">' +
  steps.map((step, i) => `<li${i === current ? ' aria-current="step"' : ''}>${i < current ? '✓ ' : ''}${step}</li>`).join('') + '</ol>';

export function setupServers({ added, closeMenu }) {
  const dialog = document.querySelector('#server-setup');
  const query = (s) => dialog.querySelector(s);
  const api = (body) => window.edenApi.servers(body);
  let version = 0,
    settings,
    operations = [],
    historyUnavailable = false,
    ticket,
    previous,
    requestName = '',
    draft = {},
    model,
    job = false,
    timer,
    launchHosted = window.edenApi.launchHosted;
  function page(title, intro, html) {
    dialog.innerHTML = `<header><div><h2 tabindex="-1" id="setup-title">${h(title)}</h2></div><button type="button" data-do="close" aria-label="Close setup">×</button></header>
    ${intro ? '<p>' + h(intro) + '</p>' : ''}${html}<div role="alert"></div>`;
    dialog.scrollTop = 0;
    query('input:not([type=checkbox]),select,#setup-title:last-child')?.focus({ preventScroll: true });
  }
  function busy(on) {
    dialog.setAttribute('aria-busy', String(on));
    for (const element of dialog.querySelectorAll('button:not([data-do=close]),input,select')) {
      if (on && !element.disabled) {
        element.dataset.pending = 'true';
        element.disabled = true;
      } else if (!on && element.dataset.pending) {
        delete element.dataset.pending;
        element.disabled = false;
      }
    }
  }
  function unresolved() {
    return historyUnavailable || operations.some(row => row.outcome === 'unconfirmed');
  }
  function home() {
    draft = {};
    ticket = null;
    model = null;
    if (!settings.enabled)
      return page('Server setup is paused', 'The operator has disabled server sync.', '');
    page(
      'Add a server',
      '',
      operationHistory() +
        '<h3 class="setup-group">Connect</h3>' +
        menu('remote', 'Existing VPS', 'SSH') +
        menu('hardware', 'Home server', 'Pi, NAS or bare metal') +
        menu('pair', 'One command', settings.pairing ? 'Pair a machine' : 'Receiver off') +
        '<h3 class="setup-group">Provider setup</h3>' +
        (unresolved()
          ? '<p>Check existing requests before ordering.</p>' + actions('Check again', 'reload', '')
          : menu('new', 'New hosted VPS', 'Billing or prepaid')),
    );
  }
  function operationHistory() {
    if (historyUnavailable)
      return '<p role="status">Request history unavailable. Check your provider.</p>' +
        Object.keys(vendors).map(id => `<a class="provider-link" target="_blank" rel="noopener noreferrer" href="${vendors[id][1]}">${vendorName(id)} ↗</a>`).join('');
    const recent = [...operations].sort((a,b) => b.updated - a.updated);
    const section = (pending, title) => {
      const rows = recent.filter(row => (row.outcome === 'unconfirmed') === pending);
      if (!rows.length) return '';
      return `<details class="setup-orders"${pending ? ' open' : ''}><summary>${title} · ${rows.length}</summary>${rows.map(row =>
        `<div class="order-row"><strong>${h(row.label)}</strong> · ${h(vendorName(row.vendor))}<small>${h(row.outcome)}${row.reference ? ' · ' + h(row.reference) : ''} · ${h(new Date(row.updated * 1000).toLocaleString())}</small>
        ${pending ? `<button type="button" data-order="${h(row.operation)}">Review outcome</button>` : ''}</div>`).join('')}</details>`;
    };
    return section(true, 'Needs verification') + section(false, 'Recent requests');
  }
  function reconcile(row) {
    provider = row.vendor;
    page(
      'Check ' + vendorName(provider),
      'Look up ' +
        row.label +
        ' in the provider console. Recording an outcome sends no order and makes no provider changes.',
      list([['Request', row.label], ['Reference', row.reference || 'Not recorded']]) +
        vendorLink(1, 'Check provider') +
        '<form id="provider-outcome"><input type="hidden" name="operation" value="' +
        h(row.operation) +
        '">' +
        '<label>Provider outcome<select name="outcome" required><option value="">Choose…</option>' +
        '<option value="found">Provider confirmed setup</option><option value="absent">Provider confirmed no setup</option></select></label>' +
        '<label>Provider reference if confirmed<input name="reference" maxlength="101" value="' +
        h(row.reference || '') +
        '"></label>' +
        '<label>Type ' +
        h(row.label) +
        ' to confirm<input name="label" required autocomplete="off"></label>' +
        actions('Record locally', null, '<button type="button" data-do="home">Leave unresolved</button>') +
        '</form>',
    );
    const label = query('[name=label]');
    label.oninput = () => label.setCustomValidity(label.value === row.label ? '' : 'Enter the exact label.');
    query('[name=reference]').readOnly = true;
    query('[name=outcome]').onchange = (event) => {
      const field = query('[name=reference]');
      field.required = event.target.value === 'found';
      field.readOnly = !field.required;
      field.value = field.required ? row.reference || '' : '';
    };
  }
  function form(kind) {
    previous = kind;
    const hardware = kind === 'hardware';
    page(
      'Connect over SSH',
      '',
      `<form id="ssh-setup">
      <div class="setup-switch" role="group" aria-label="Machine type">
        <button type="button" data-kind="remote" aria-pressed="${!hardware}">VPS</button>
        <button type="button" data-kind="hardware" aria-pressed="${hardware}">Home server</button>
      </div>
      <label>Island name<input required maxlength="48" name="label" autocomplete="off" placeholder="${hardware ? 'Sample node' : 'Production'}" value="${h(draft.label)}"></label>
      <label>SSH alias or user@host<input required maxlength="320" name="target" autocapitalize="off" spellcheck="false" autocomplete="off" placeholder="deploy@server.example" value="${h(draft.target)}"></label>
      <label class="setup-check"><input name="labels" type="checkbox" ${draft.labels ? 'checked' : ''}>Show real workload names</label>
      <small>Verify the host fingerprint in Terminal. Keys stay on this computer.</small>
      <details><summary>${hardware ? 'Home network & requirements' : 'SSH requirements'}</summary><p>${hardware ? 'Enable SSH on your device. Use its LAN address or your private VPN. ' : ''}Verify the host fingerprint using a trusted source, then sign in once from Terminal. Eden uses your existing SSH key and needs Python 3.8 or newer on the server. Use an alias for custom ports.</p><p>Keep passwords and private keys out of this form. No agent is installed.</p>${hardware ? '<a href="https://www.raspberrypi.com/documentation/computers/remote-access.html#ssh" target="_blank" rel="noopener noreferrer">Raspberry Pi SSH guide ↗</a>' : ''}</details>
      ${actions('Review connection')}
    </form>`,
    );
    query('[name=label]').focus();
  }
  let provider = null,
    activeInvite,
    pollTimer,
    countdown;
  const vendors = {
    hostinger: ['Hostinger', 'https://hpanel.hostinger.com/vps', 'https://www.hostinger.com/vps-hosting'],
    hetzner: ['Hetzner', 'https://console.hetzner.cloud/', 'https://www.hetzner.com/cloud/'],
    digitalocean: [
      'DigitalOcean',
      'https://cloud.digitalocean.com/droplets',
      'https://www.digitalocean.com/pricing/droplets',
    ],
    vultr: ['Vultr', 'https://my.vultr.com/', 'https://www.vultr.com/pricing/'],
  };
  const vendorName = (id) => vendors[id]?.[0] || 'Cloud';
  const vendorLink = (index, label) =>
    `<a href="${vendors[provider][index]}" target="_blank" rel="noopener noreferrer">${h(label)} ↗</a>`;
  const backNew = '<button type="button" data-do="new">Back</button>';
  function hosted() {
    const connected = settings.vendor || (settings.hostinger ? 'hostinger' : null);
    const title = vendorName(provider);
    const tabs = Object.keys(vendors)
      .map(
        (id) =>
          `<button type="button" aria-pressed="${provider === id}" data-vendor="${id}"><i></i>${vendors[id][0]}</button>`,
      )
      .join('');
    page(
      'New hosted VPS',
      '',
      `<div class="vendor-options" role="group" aria-label="Cloud providers">${tabs}</div>
      ${provider ? `<section class="vendor-panel">
        <h3>${title} · ${provider === 'hostinger' ? 'Prepaid' : 'Metered'}</h3>
        <div>${vendorLink(2, provider === 'hostinger' ? 'Choose a plan' : 'Pricing')} ${vendorLink(1, provider === 'hostinger' ? 'Open hPanel' : 'Provider console')}</div>
        ${
          connected === provider
            ? `<button class="launch full" type="button" data-do="catalog">${provider === 'hostinger' ? 'Set up a purchased VPS' : 'Browse server plans'}</button>
           <details><summary>Connected account</summary><p>Disconnect setup access on this computer. The account and servers stay active.</p>
           <button class="full" type="button" data-do="disconnect">Disconnect ${title} API</button></details>`
            : `<p>On macOS, open <strong>Eden-Cloud.command</strong>, or run <code>python3 -m console.server --launch --open --cloud</code> from the project directory. Choose ${title} and enter a short-lived API token in Terminal to enable setup for 15 minutes.</p>`
        }
      </section>
      <p>${provider === 'hostinger' ? 'Purchase plans in hPanel. Eden can activate an unused plan.' : 'Creating a server starts provider billing. You’ll review the price before confirming.'}</p>` : '<p role="status">Choose a provider to review its setup options.</p>'}` +
        '<footer>'+cancel+'</footer>',
    );
  }
  function options(field, rows, selected) {
    return (
      '<option value="">Choose…</option>' +
      rows
        .map(
          (item) =>
            `<option value="${h(item.id)}" ${String(selected) === String(item.id) ? 'selected' : ''}>${h(item.name)}</option>`,
        )
        .join('')
    );
  }
  function filterPlans(event) {
    const region = query('[name=regions]').value;
    const sizes = query('[name=plans]'),
      images = query('[name=systems]');
    const plans = model.plans
      .filter((item) => item.quotes[region])
      .sort((a, b) => a.quotes[region] - b.quotes[region]);
    sizes.innerHTML = options(
      'plans',
      plans.map((item) => ({
        ...item,
        name: item.name + ' · ' + model.currency + ' ' + Number(item.quotes[region]) + '/mo',
      })),
      event?.target === query('[name=regions]') ? '' : sizes.value || (event ? '' : draft.plans),
    );
    const chosen = plans.find((plan) => plan.id === sizes.value);
    const imagesHere = chosen
      ? model.systems.filter(
          (item) => item.regions.includes(region) && item.arch === chosen.arch && item.disk <= chosen.disk,
        )
      : [];
    images.innerHTML = options('systems', imagesHere, event ? '' : images.value || draft.systems);
    query('.cloud-price').textContent = chosen
      ? imagesHere.length
        ? model.currency +
          ' ' +
          Number(chosen.quotes[region]) +
          ' / month · ' +
          chosen.arch +
          (provider === 'hetzner' ? ' · IPv4 included' : '')
        : 'No compatible images here. Choose a different plan.'
      : !region ? 'Choose a region' : plans.length ? 'Select a plan' : 'No plans in this region';
    sizes.disabled = !plans.length;
    images.disabled = !imagesHere.length;
    query('button[type=submit]').disabled = !imagesHere.length;
  }
  function choices() {
    previous = 'catalog';
    const title = vendorName(provider),
      prepaid = provider === 'hostinger';
    if (!model.plans.length || !model.regions.length || !model.systems.length)
      return page(
        prepaid ? 'No unused plans' : 'No compatible plans',
        prepaid
          ? 'Only purchased VPSs awaiting initial setup appear here.'
          : 'Check your account or open the provider console.',
        vendorLink(1, title) + actions('Connect via SSH', 'remote', backNew),
      );
    if (!model.keys.length)
      return page(
        'Save a public key',
        'Add a public SSH key to your ' + title + ' account and reload the choices.',
        vendorLink(1, title) + actions('Reload choices', 'catalog', backNew),
      );
    const selectors = Object.entries(
      prepaid
        ? { plans: 'Purchased VPS', regions: 'Region', systems: 'Operating system', keys: 'SSH public key' }
        : { regions: 'Region', plans: 'Server plan', systems: 'Operating system', keys: 'SSH public key' },
    )
      .map(
        ([field, label]) =>
          `<label>${label}<select name="${field}" required>${options(field, model[field], draft[field])}</select></label>`,
      )
      .join('');
    page(
      'Set up on ' + title,
      prepaid
        ? 'Choose the location, image and SSH key for your unused plan.'
        : 'Select a region and plan to see compatible Linux images.',
      `<form id="cloud-setup">
      ${prepaid ? '' : `<label>Hostname<input required name="label" minlength="2" maxlength="48" autocomplete="off" placeholder="my-server" pattern="[a-z](?:[a-z0-9]|-){0,46}[a-z0-9]" value="${h(draft.label)}"></label>`}
      ${selectors}
      ${prepaid ? '' : `${settings.pairing ? `<label class="setup-check"><input type="checkbox" name="auto" ${draft.auto ? 'checked' : ''}>Pair this server on first boot</label>` : '<small>One-command enrollment is off. Connect via SSH after creation.</small>'}`}
      ${prepaid ? '<small>Existing plan · No new order</small>' : '<p class="cloud-price" role="status"></p>'}
      ${actions('Review setup', null, backNew)}</form>`,
    );
    if (!prepaid) {
      query('[name=plans]').onchange = filterPlans;
      query('[name=regions]').onchange = filterPlans;
      filterPlans();
    }
  }
  function review(value) {
    const p = value.plan,
      prepaid = p.kind === 'hostinger',
      paid = !!p.cost;
    ticket = value.ticket;
    requestName = p.label || p.selection?.plans?.name || vendorName(provider);
    const edit = '<button type="button" data-do="edit">Edit</button>';
    if (p.kind === 'revoke') {
      page(
        'Revoke ' + p.label + '?',
        'Remove this island and its receiver history. The server stays running. Remove the observer separately on the server.',
        actions('Revoke device', 'confirm', '<button type="button" data-do="close">Cancel</button>'),
      );
      return query('footer button').focus();
    }
    const names = { regions: 'Location', plans: prepaid ? 'Subscription' : 'Plan', systems: 'System', keys: 'Public key' };
    const details = list(p.selection
      ? Object.entries(p.selection).map(([field, item]) => [names[field] || field, item.name])
      : [['Target', p.target], ['Island', p.label], ['Workload names', p.labels ? 'Shared' : 'Hidden']]);
    if (paid) {
      return page(
        'Create a paid VPS?',
        vendorName(p.kind) + ' · ' + p.label,
        `<strong class="cloud-price">${h(p.cost)} estimated</strong>${details}
      <p>Creating this server starts billing. Traffic, taxes and other usage can change the final amount. Manage billing and deletion with ${vendorName(p.kind)}.</p>
      <p>${p.auto ? 'The provider can see a one-use invitation in cloud-init for 10 minutes. First boot installs the observer as a system service.' : 'Connect via SSH after creation. No observer will be installed.'}</p>
      <form id="charge-confirm"><label>Type ${h(p.label)} to confirm charges<input required name="charge" autocomplete="off" autocapitalize="off" pattern="${h(p.label)}"></label>${actions('Create paid VPS', null, edit)}</form>`,
      );
    }
    page(
      prepaid ? 'Activate this VPS?' : 'Connect this server?',
      prepaid
        ? 'Hostinger will install the chosen system on this unused plan. Verify the SSH fingerprint before connecting.'
        : 'Eden will read the first observation, then save this connection locally for automatic refresh.',
      details +
        '<p>' +
        (prepaid
          ? 'This activates an existing subscription. No new order will be placed.'
          : 'Read-only access · No installation') +
        '</p>' +
        actions(prepaid ? 'Activate VPS' : 'Connect server', 'confirm', edit),
    );
  }
  function pair() {
    if (!settings.pairing)
      return page(
        'One command',
        'Enrollment is off. You can still connect a trusted machine over SSH.',
        `<section class="vendor-panel"><h3>Always-on receiver</h3>
      <p>On macOS, open <strong>Eden-Receiver.command</strong>, or run <code>python3 -m deploy.receiver_install</code> from the project directory to review the opt-in. Enabling it publishes an authenticated HTTPS receiver on TCP 9443 on the coordinator host.</p>
      <p>Your console and cloud credentials stay on this computer. The receiver stores recent readings and device registrations. Use the same command to stop it.</p></section>` +
          actions('Connect via SSH', 'remote'),
      );
    page(
      'Pair a server',
      '',
      `<form id="pair-setup">
      <label>Island name <small>Optional</small><input name="label" maxlength="48" autocomplete="off" placeholder="Test node"></label>
      <label>Server type<select name="vendor"><option value="hardware">Home server · Raspberry Pi</option>${Object.entries(
        vendors,
      )
        .map(([key, [name]]) => `<option value="${key}">${name}</option>`)
        .join('')}<option value="other">Other VPS or hardware</option></select></label>
      <fieldset class="setup-mode"><legend>Observer</legend>
        <label><input type="radio" name="mode" value="install" checked>Linux service<small>Runs with systemd</small></label>
        <label><input type="radio" name="mode" value="foreground">Foreground<small>Until Terminal closes</small></label>
      </fieldset>
      <label class="setup-check"><input name="labels" type="checkbox">Show real workload names</label>
      <label class="setup-check"><input name="threats" type="checkbox">Allow anonymous threat counts</label>
      <small>Optional. Start monitoring separately from the shield. Raw logs stay on this server.</small>
      <small>Requires Python 3.8+ and outbound HTTPS on port 9443. Runs as the current account. A user service needs a running user manager after logout.</small>
      ${actions('Create command')}</form>`,
    );
  }
  function stopWatching() {
    clearTimeout(pollTimer);
    clearInterval(countdown);
  }
  function waiting(invite, description) {
    stopWatching();
    activeInvite = invite;
    const id = invite.id;
    const serial = version;
    page(
      'Waiting for your server',
      description || 'Run this once in the terminal of the server you want to add.',
      `${progress([invite.command ? 'Issued' : 'Requested', 'First reading', 'Verified'], 1)}
     <p role="status" id="pair-status">Waiting for the first observation…</p>
     ${
       invite.command
         ? `<button type="button" class="launch full" data-do="copy">Copy command</button>
     <details><summary>Inspect command</summary><textarea readonly spellcheck="false" aria-label="One-time command"></textarea></details>
     <small>Keep this single-use command private. It can stay in your clipboard or shell history. <span id="pair-ttl"></span></small>`
         : '<small>The receiver will add the island automatically. If you lost the command, cancel and create another.</small>'
     }
     <small>Closing keeps this invitation active.</small><footer><button data-do="cancel" type="button">Cancel invitation</button><button type="button" data-do="close">Close</button></footer>`,
    );
    if (invite.command) {
      query('textarea').value = invite.command;
      const clock = () => {
        const left = Math.max(0, invite.expires - Math.floor(Date.now() / 1000));
        const ttl = query('#pair-ttl');
        if (!left) {
          const field = query('textarea');
          if (field) field.value = '';
          const button = query('[data-do=copy]');
          if (button) { button.disabled = true; button.textContent = 'Command expired'; }
          clearInterval(countdown);
        }
        if (ttl) ttl.textContent = `Expires in ${Math.floor(left / 60)}m ${left % 60}s.`;
      };
      countdown = setInterval(clock, 1000);
      clock();
    }
    const watch = async () => {
      if (serial !== version || !dialog.open || activeInvite?.id !== id) return;
      try {
        const result = await api({ action: 'watch', id });
        if (serial !== version || !dialog.open || activeInvite?.id !== id) return;
        if (result.state === 'done') {
          stopWatching();
          activeInvite = null;
          return follow(result);
        }
        if (result.state === 'expired') {
          stopWatching();
          activeInvite = null;
          return page(
            'Invitation ended',
            'No verified observation arrived. Check the server clock and that it can reach the receiver.',
            actions('New command', 'pair'),
          );
        }
      } catch (error) {
        const note = query('#pair-status');
        if (note) note.textContent = error.message || 'Checking the private connection…';
      }
      if (serial === version && activeInvite?.id === id) pollTimer = setTimeout(watch, 4000);
    };
    pollTimer = setTimeout(watch, invite.command ? 3000 : 100);
  }
  async function copy() {
    const field = query('textarea');
    if (!field?.value || Date.now() >= activeInvite.expires * 1000) return;
    try {
      await navigator.clipboard.writeText(field.value);
      if (field.isConnected && field.value) query('[data-do=copy]').textContent = 'Copied ✓';
    } catch {
      if (!field.isConnected || !field.value) return;
      query('details').open = true;
      field.focus();
      field.select();
      query('[data-do=copy]').textContent = 'Select and copy the command below';
    }
  }
  async function follow(result) {
    if (result.state === 'starting') {
      job = true;
      if (dialog.open)
        page(
          requestName ? 'Setting up ' + requestName : 'Setting up',
          result.message,
          progress(['Submitted', 'Checking', 'Result'], 1) +
          '<p role="status">Setup continues if you close this window.</p>',
        );
      clearTimeout(timer);
      const serial = version;
      timer = setTimeout(async () => {
        try {
          const next = await api({ action: 'status' });
          if (serial === version || !dialog.open) await follow(next);
        } catch {
          if (serial !== version && dialog.open) return;
          job = false;
          if (dialog.open) page('Status unavailable', 'Check the existing request before trying again.', actions('Check status', 'reload', ''));
        }
      }, 1100);
      return;
    }
    job = false;
    if (result.state === 'revoked') {
      dialog.close();
      await window.Eden.refresh({ quiet: true });
      window.Eden.toast(result.label + ' revoked.', 'success');
      return;
    }
    if (result.state === 'done') {
      await window.Eden.refresh({ quiet: true });
      if (dialog.open) {
        dialog.close();
        added(result.host);
      }
      window.Eden.toast(result.label + ' connected.', 'success');
      return;
    }
    if (!dialog.open) {
      window.Eden.toast(result.message || 'Setup requested. Check your provider console.');
      return;
    }
    if (result.operations) operations = result.operations;
    historyUnavailable = Boolean(result.history_unavailable);
    if (result.state === 'failed' && previous === 'catalog' && unresolved()) return home();
    if (result.state === 'created') {
      provider = result.vendor;
      const note =
        vendorName(provider) +
        ' accepted ' +
        result.label +
        ' · #' +
        result.reference +
        '. Billing is managed by the provider.';
      if (result.pair) return waiting({ id: result.pair }, note + ' Waiting for first boot.');
      draft = {};
      return page(
        'Server requested',
        note + ' Verify its host key before connecting.',
        progress(['Accepted','Verify host','First reading'], 1) + vendorLink(1, 'Open provider') + actions('Connect via SSH', 'remote'),
      );
    }
    if (result.state === 'provisioned') {
      draft = { target: result.hostname ? 'root@' + result.hostname : '' };
      page(
        'Hostinger is setting up your VPS',
        'Check its status and verify its SSH fingerprint before connecting. You can return when it is running.',
        progress(['Activated','Verify host','First reading'], 1) + panel + actions('Continue to SSH', 'remote'),
      );
    } else if (result.state === 'failed') {
      page(
        'Check setup',
        result.message,
        previous === 'catalog'
          ? vendorLink(1, 'Check provider') + actions('Refresh choices', 'catalog')
          : previous === 'revoke' ? actions('Close', 'close', '') : actions('Edit connection', 'edit'),
      );
    } else home();
  }
  function fail(message) {
    job = false;
    if (!dialog.open) return;
    busy(false);
    if (!query('footer,.setup-choice,.setup-provider'))
      page('Check setup', '', actions('Reload', 'reload', ''));
    query('[role=alert]').textContent = message;
  }
  async function run(action, values) {
    if (action === 'confirm' && (!ticket || dialog.getAttribute('aria-busy') === 'true')) return;
    if (action === 'confirm' && previous === 'catalog' && unresolved()) return home();
    const serial = ++version;
    if (action === 'reload') clearTimeout(timer);
    busy(true);
    try {
      if (action === 'reload') {
        const [config, result] = await Promise.all([api(), api({ action: 'status' })]);
        if (serial !== version) return;
        settings = config;
        operations = result.operations || [];
        historyUnavailable = Boolean(result.history_unavailable);
        provider = config.vendor || (config.hostinger ? 'hostinger' : null);
        job = result.state === 'starting';
        if (job) await follow(result);
        else if (operations.some((row) => row.outcome === 'unconfirmed') || historyUnavailable) home();
        else if (result.pending) waiting({ id: result.pending });
        else if (launchHosted && (config.vendor || config.hostinger) && config.enabled) {
          launchHosted = false;
          hosted();
        } else home();
      } else if (action === 'reconcile') {
        await api({ action, ...values });
        if (serial === version) await run('reload');
      } else {
        const result = await api(
          action === 'confirm'
            ? { action, ticket, ...values }
            : action === 'review'
              ? { action, values }
              : action === 'invite'
                ? { action, ...values }
                : action === 'cancel'
                  ? { action, id: activeInvite.id }
                  : action === 'catalog' && provider !== 'hostinger'
                    ? { action, vendor: provider }
                    : { action },
        );
        if (action === 'confirm') {
          if (serial === version) ticket = null;
          if (serial === version || !dialog.open) return await follow(result);
          return;
        }
        if (serial !== version) return;
        if (action === 'invite') return waiting(result);
        if (action === 'cancel') {
          stopWatching();
          activeInvite = null;
          return home();
        }
        if (action === 'disconnect') {
          settings = result;
          hosted();
        } else if (action === 'catalog') {
          model = result;
          choices();
        } else review(result);
      }
    } catch (error) {
      if (serial !== version) return;
      if (action === 'confirm') {
        ticket = null;
        page('Check request', error.message || 'The outcome is unknown.',
          (previous === 'catalog' ? vendorLink(1, 'Check provider') : '') +
          actions('Check status', 'reload', draft.kind === 'ssh' ? '<button data-do="edit">Edit</button>' : ''));
      } else if (action === 'catalog') {
        page('Check provider access', error.message,
          '<p>Access expires after 15 minutes. Reconnect in Eden-Cloud.command if needed.</p>' +
          actions('Reload access', 'reload', backNew));
      } else if (action === 'cancel') {
        stopWatching();
        activeInvite = null;
        page('Check invitation', 'Cancellation could not be verified.', actions('Check status', 'reload', ''));
      } else fail(error.message);
    } finally {
      if (serial === version) busy(false);
    }
  }
  dialog.addEventListener('submit', (event) => {
    event.preventDefault();
    const form = event.target;
    if (dialog.getAttribute('aria-busy') === 'true') return;
    const fields = new FormData(form);
    if (form.id === 'provider-outcome') return run('reconcile', Object.fromEntries(fields));
    if (form.id === 'charge-confirm') return run('confirm', { charge: fields.get('charge') });
    if (form.id === 'pair-setup')
      return run('invite', {
        label: fields.get('label').trim(),
        vendor: fields.get('vendor'),
        mode: fields.get('mode'),
        labels: fields.has('labels'),
        ...(fields.has('threats') ? { threats: true } : {}),
      });
    if (form.id === 'ssh-setup')
      draft = {
        kind: 'ssh',
        label: fields.get('label').trim(),
        target: fields.get('target').trim(),
        labels: fields.has('labels'),
      };
    else if (provider !== 'hostinger')
      draft = { kind: provider, ...Object.fromEntries(fields), auto: fields.has('auto') };
    else
      draft = { kind: 'hostinger', ...Object.fromEntries([...fields].map(([key, v]) => [key, Number(v)])) };
    run('review', draft);
  });
  dialog.addEventListener('click', (event) => {
    const kind = event.target.closest('button')?.dataset.kind;
    if (kind) {
      draft = { label: query('[name=label]').value, target: query('[name=target]').value, labels: query('[name=labels]').checked };
      form(kind);
      query('[data-kind=' + kind + ']').focus();
      return;
    }
    const order = event.target.closest('button')?.dataset.order;
    if (order) return reconcile(operations.find((row) => row.operation === order));
    const action = event.target.closest('button')?.dataset.do;
    const vendor = event.target.closest('button')?.dataset.vendor;
    if (vendors[vendor]) {
      provider = vendor;
      draft = {};
      return hosted();
    }
    if (action === 'pair') return pair();
    if (action === 'copy') return copy();
    if (action === 'cancel') {
      stopWatching();
      return run('cancel');
    }
    if (action === 'close') dialog.close();
    if (action === 'home') home();
    if (['remote', 'hardware'].includes(action)) form(action);
    if (action === 'new' && !unresolved()) hosted();
    if (action === 'edit') previous === 'catalog' ? choices() : form(previous);
    if (['catalog', 'confirm', 'reload', 'disconnect'].includes(action)) run(action);
  });
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    version++;
    stopWatching();
    activeInvite = null;
    dialog.replaceChildren();
  });
  document.querySelector('#inspector').addEventListener('click', (ev) => {
    const host = ev.target.closest('[data-revoke]')?.dataset.revoke;
    if (!host) return;
    previous = 'revoke';
    page('Review device', 'Checking the island…', '');
    dialog.showModal();
    run('review', { kind: 'revoke', host });
  });
  document.querySelector('#add-server').addEventListener('click', () => {
    closeMenu();
    page('Add a server', job ? 'Checking setup…' : 'Loading options…', '');
    dialog.showModal();
    run('reload');
  });
  if (launchHosted) queueMicrotask(() => document.querySelector('#add-server').click());
}
