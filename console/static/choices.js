// Enhance single selects on demand. The original form control owns its label,
// value, validation and events, including when a workspace redraws the form.
(() => {
  if (!HTMLElement.prototype.showPopover) return;
  let current;
  const eligible = (field) => field instanceof HTMLSelectElement &&
    !field.multiple && field.size <= 1 && !field.matches(':disabled') && field.options.length;

  function open(field, initialKey) {
    current?.close();
    const modal = field.closest('dialog');
    const workspace = field.matches('.tool-select');
    const menu = document.createElement('div');
    menu.id = 'choice-list';
    menu.className = 'choice-list';
    const layer = document.createElement('div');
    layer.className = 'choice-layer';
    layer.popover = 'manual';
    layer.append(menu);
    menu.tabIndex = 0;
    menu.setAttribute('role', 'listbox');
    const label = field.getAttribute('aria-label') ||
      field.labels?.[0]?.firstChild?.textContent?.trim() || 'Options';
    menu.setAttribute('aria-label', label);
    const items = [];
    let active = -1;
    let query = '';
    let typedAt = 0;
    let frame = 0;
    const controller = new AbortController();
    const listen = (target, type, fn) =>
      target?.addEventListener(type, fn, { capture: true, signal: controller.signal });

    for (const option of field.options) {
      if (option.hidden || option.parentElement.hidden) continue;
      const row = document.createElement('div');
      row.id = 'choice-' + option.index;
      row.setAttribute('role', 'option');
      row.setAttribute('aria-selected', String(option.selected));
      if (option.matches(':disabled')) row.setAttribute('aria-disabled', 'true');
      if (workspace) {
        const link = [...document.querySelectorAll('.tool-nav a')].find(a => a.hash === '#' + option.value);
        const icon = link?.querySelector('svg')?.cloneNode(true);
        if (icon) row.append(icon);
      }
      const text = document.createElement('span');
      text.textContent = option.label;
      row.append(text);
      row.dataset.position = items.length;
      items.push({ option, row });
      menu.append(row);
    }
    const available = items.map(({ option }, index) => option.matches(':disabled') ? -1 : index)
      .filter(index => index >= 0);
    if (!available.length) return;
    const selected = items.findIndex(item => item.option.selected);
    const observer = new MutationObserver(records => {
      if (!field.isConnected || field.matches(':disabled') || modal?.open === false ||
          records.some(record => field.contains(record.target))) close();
    });
    function close(restore = false) {
      if (controller.signal.aborted) return;
      controller.abort();
      observer.disconnect();
      cancelAnimationFrame(frame);
      current = null;
      layer.remove();
      field.removeAttribute('aria-controls');
      field.removeAttribute('aria-expanded');
      if (restore && field.isConnected) field.focus({ preventScroll: true });
    }
    function highlight(index, reveal = true) {
      if (active >= 0) items[active].row.classList.remove('is-active');
      active = index;
      const { row } = items[index];
      row.classList.add('is-active');
      menu.setAttribute('aria-activedescendant', row.id);
      if (reveal) row.scrollIntoView({ block: 'nearest' });
    }
    function commit(index) {
      const option = items[index]?.option;
      if (!option || option.matches(':disabled')) return;
      close(true);
      if (!field.contains(option) || !eligible(field) || option.selected) return;
      field.selectedIndex = option.index;
      field.dispatchEvent(new Event('input', { bubbles: true }));
      field.dispatchEvent(new Event('change', { bubbles: true }));
    }
    function place() {
      frame = 0;
      const rect = field.getBoundingClientRect();
      const vv = window.visualViewport;
      const x = vv?.offsetLeft || 0, y = vv?.offsetTop || 0;
      const width = vv?.width || innerWidth, height = vv?.height || innerHeight;
      if (!rect.width || rect.bottom < y || rect.top > y + height) return close();
      const below = height + y - rect.bottom - 16;
      const above = rect.top - y - 16;
      const span = Math.min(width - 20, Math.max(rect.width, workspace ? 224 : 200));
      menu.style.width = span + 'px';
      menu.style.left = Math.max(x + 10, Math.min(rect.left, x + width - span - 10)) + 'px';
      const desired = Math.min(366, menu.scrollHeight + 2);
      const flip = below < desired && above > below;
      const room = Math.max(above, below);
      const cover = room < Math.min(desired, 112);
      const limit = Math.min(366, cover ? height - 20 : flip ? above : below);
      menu.style.maxHeight = limit + 'px';
      menu.style.top = (cover ? y + 10 : flip ? rect.top - 6 - menu.offsetHeight : rect.bottom + 6) + 'px';
    }
    function position(event) {
      if (!frame && event.target !== menu) frame = requestAnimationFrame(place);
    }
    function type(key) {
      const now = performance.now();
      query = (now - typedAt < 700 ? query : '') + key.toLocaleLowerCase();
      typedAt = now;
      const start = available.indexOf(active) + (query.length === 1 ? 1 : 0);
      for (let i = 0; i < available.length; i++) {
        const index = available[(start + i) % available.length];
        if (items[index].option.label.trim().toLocaleLowerCase().startsWith(query)) {
          highlight(index);
          break;
        }
      }
    }
    function keydown(event) {
      if (event.isComposing || event.ctrlKey || event.metaKey) return;
      const { key } = event;
      if (key === 'Tab') return close(true);
      event.stopPropagation();
      event.preventDefault();
      if (key === 'Escape') return close(true);
      if (key === 'Enter' || key === ' ') return commit(active);
      const page = Math.max(1, Math.floor(menu.clientHeight / items[active].row.offsetHeight) - 1);
      const delta = { ArrowUp: -1, ArrowDown: 1, Home: -available.length, End: available.length,
        PageUp: -page, PageDown: page }[key];
      if (delta !== undefined) {
        query = '';
        highlight(available[Math.max(0, Math.min(available.length - 1, available.indexOf(active) + delta))]);
      } else if (key.length === 1 && !event.altKey) type(key);
    }
    function rowAt(event) {
      return Number(event.target.closest('[role=option]')?.dataset.position);
    }
    field.focus({ preventScroll: true });
    // Keep the popup within its owning landmark, including in the top layer.
    (modal || field.closest('main, [role=main], header.topbar, aside') || document.body).append(layer);
    field.setAttribute('aria-controls', menu.id);
    field.setAttribute('aria-expanded', 'true');
    current = { field, close };
    layer.showPopover();
    place();
    if (!current) return;
    highlight(available.includes(selected) ? selected : available[0]);
    menu.focus({ preventScroll: true });
    if (initialKey) type(initialKey);
    listen(menu, 'keydown', keydown);
    listen(menu, 'pointermove', (event) => {
      const index = rowAt(event);
      if (event.pointerType === 'mouse' && index !== active && available.includes(index))
        highlight(index, false);
    });
    listen(menu, 'click', (event) => commit(rowAt(event)));
    // A dismissal tap must never activate the action underneath the list.
    listen(layer, 'pointerdown', event => {
      if (event.target === layer) event.preventDefault();
    });
    listen(layer, 'click', event => {
      if (event.target === layer) close(true);
    });
    listen(document, 'focusin', event => {
      if (event.target !== field && !layer.contains(event.target)) close();
    });
    listen(modal, 'close', () => close());
    listen(window, 'resize', position);
    listen(window, 'scroll', position);
    listen(window.visualViewport, 'resize', position);
    listen(window.visualViewport, 'scroll', position);
    listen(window, 'blur', () => close());
    listen(window, 'hashchange', () => close());
    // Watch only the open field and its parent chain, never every map update.
    for (let parent = field.parentElement; parent; parent = parent.parentElement)
      observer.observe(parent, { childList: true });
    observer.observe(field, { attributes: true, attributeFilter: ['disabled', 'hidden', 'selected'],
      childList: true, subtree: true, characterData: true });
  }

  document.addEventListener('mousedown', (event) => {
    if (event.button === 0 && eligible(event.target)) event.preventDefault();
  }, true);
  document.addEventListener('click', (event) => {
    if (!eligible(event.target)) return;
    event.preventDefault();
    if (current?.field === event.target) current.close(true);
    else open(event.target);
  }, true);
  document.addEventListener('keydown', (event) => {
    if (!eligible(event.target) || event.ctrlKey || event.metaKey || event.isComposing) return;
    const show = ['Enter', ' ', 'ArrowDown', 'ArrowUp', 'F4'].includes(event.key);
    if (!show && (event.altKey || event.key.length !== 1)) return;
    event.preventDefault();
    event.stopPropagation();
    open(event.target, show ? '' : event.key);
  }, true);
})();
