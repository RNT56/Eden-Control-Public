// A shared gesture recognizer keeps taps, orbit, trackpad zoom and two-finger gestures distinct.
export function gestures(surface, { orbit, pan, zoom, hover, tap, start, end, reset }) {
  const pointers = new Map();
  let dragged = false,
    previous,
    first,
    rotate = false,
    panKey = false;
  const point = (event) => ({ x: event.clientX, y: event.clientY });
  function pose() {
    const [a, b] = pointers.values();
    return b
      ? {
          x: (a.x + b.x) / 2,
          y: (a.y + b.y) / 2,
          distance: Math.hypot(a.x - b.x, a.y - b.y),
          angle: Math.atan2(a.y - b.y, a.x - b.x),
        }
      : a;
  }
  function cancel() {
    pointers.clear();
    first = previous = null;
    panKey = false;
    surface.classList.remove('moving');
    end?.(true);
    hover?.(null);
  }
  surface.addEventListener('contextmenu', (e) => e.preventDefault());
  surface.addEventListener(
    'wheel',
    (e) => {
      e.preventDefault();
      hover?.(null);
      const delta = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? surface.clientHeight : 1);
      zoom(
        Math.exp(Math.min(0.44, Math.max(-0.44, -delta * (e.ctrlKey ? 0.009 : 0.0018)))),
        e.clientX,
        e.clientY,
      );
    },
    { passive: false },
  );
  surface.addEventListener('pointerdown', (e) => {
    if (e.button > 2 || pointers.size >= 2) return;
    surface.setPointerCapture(e.pointerId);
    pointers.set(e.pointerId, point(e));
    previous = pose();
    if (pointers.size === 1) {
      first = previous;
      dragged = false;
      rotate = orbit && e.button === 0 && !e.shiftKey && !panKey;
      start?.();
      hover?.(null);
    } else {
      dragged = true;
    }
  });
  surface.addEventListener('pointermove', (e) => {
    if (!pointers.size) {
      if (e.pointerType !== 'touch') hover?.(e);
      return;
    }
    if (!pointers.has(e.pointerId)) return;
    pointers.set(e.pointerId, point(e));
    const current = pose();
    if (
      !dragged &&
      Math.hypot(first.x - current.x, first.y - current.y) < (e.pointerType === 'touch' ? 7 : 4)
    )
      return;
    dragged = true;
    surface.classList.add('moving');
    const dx = current.x - previous.x,
      dy = current.y - previous.y;
    if (pointers.size === 2) {
      if (previous.distance > 6 && current.distance > 6) {
        zoom(current.distance / previous.distance, current.x, current.y);
        const delta = current.angle - previous.angle;
        orbit?.(Math.atan2(Math.sin(delta), Math.cos(delta)), 0, false);
      }
      pan(dx, dy);
    } else if (rotate) {
      const size = Math.max(330, Math.min(surface.clientWidth, surface.clientHeight));
      orbit((-dx * 5.25) / size, (dy * 3.1) / size, true);
    } else pan(dx, dy);
    previous = current;
  });
  function up(e) {
    if (!pointers.has(e.pointerId)) return;
    pointers.delete(e.pointerId);
    if (pointers.size) {
      previous = pose();
      dragged = true;
      return;
    }
    const click = !dragged && e.type === 'pointerup';
    surface.classList.remove('moving');
    end?.(click || e.type !== 'pointerup');
    if (click) tap?.(e);
    previous = first = null;
  }
  ['pointerup', 'pointercancel', 'lostpointercapture'].forEach((name) => surface.addEventListener(name, up));
  surface.addEventListener('pointerleave', () => {
    if (!pointers.size) hover?.(null);
  });
  surface.addEventListener('dblclick', (e) => {
    if (e.target === surface) reset?.(e);
  });
  const editing = (target) =>
    target?.closest?.('button,a,input,select,textarea,dialog,[contenteditable=true],[role=button]');
  addEventListener('keydown', (e) => {
    if (
      e.code === 'Space' &&
      !editing(e.target) &&
      !surface.closest('[inert]') &&
      !document.body.classList.contains('tool-open')
    ) {
      panKey = true;
      e.preventDefault();
    }
  });
  addEventListener('keyup', (e) => {
    if (e.code === 'Space') panKey = false;
  });
  addEventListener('blur', cancel);
  return cancel;
}
