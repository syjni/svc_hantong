// A tap calls. Once a touch becomes a gesture, returning to the start
// position must never turn it back into a tap.
export function enableOrbPlay(button, phone) {
  const fingers = new Map();
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const rest = [1, 0, 1, 0, 0, 1];
  const position = rest.slice();
  const velocity = rest.map(() => 0);
  let target = rest;
  let frame, lastTime, bounds, heldAt, preventCall = false;

  function reset() {
    cancelAnimationFrame(frame);
    frame = 0;
    fingers.clear();
    target = rest;
    velocity.fill(0);
    Object.assign(position, rest);
    button.classList.remove('is-playing');
    for (const key of ['--squish', '--look-x', '--look-y', '--squint']) {
      button.style.removeProperty(key);
    }
  }

  function animate(now) {
    frame = 0;
    const dt = Math.max(0, Math.min(32, now - lastTime)) / 1000;
    lastTime = now;
    let moving = false;
    // Short fixed substeps keep the spring stable on slow and 120 Hz screens.
    const steps = Math.ceil(dt * 120) || 1;
    const h = dt / steps;
    for (let i = 0; i < position.length; i++) {
      for (let n = 0; n < steps; n++) {
        velocity[i] += ((target[i] - position[i]) * 620 - velocity[i] * 31) * h;
        position[i] += velocity[i] * h;
      }
      if (reduced.matches) position[i] = target[i];
      else if (Math.abs(target[i] - position[i]) > .001 || Math.abs(velocity[i]) > .01) moving = true;
    }
    if (!moving && !fingers.size) return reset();
    const [a, b, height, x, offsetY, squint] = position;
    // The status and heading sit closer to the face than the side margins.
    const d = Math.min(1.15, height);
    const y = offsetY * (1 - Math.max(0, d - 1) * 5);
    button.classList.add('is-playing');
    // Pull the near cheek forward and let the eyes follow the finger.
    button.style.setProperty('--squish',
      `translate(${x * 100}%, ${y * 100}%) matrix(${a},${b},${b},${d},0,0) perspective(${bounds.width * 1.6}px) rotateY(${-x * 120}deg) rotateX(${y * 120}deg)`);
    button.style.setProperty('--look-x', `${x * 800}%`);
    button.style.setProperty('--look-y', `${y * 800}%`);
    button.style.setProperty('--squint', Math.max(.12, squint));
    if (moving) frame = requestAnimationFrame(animate);
  }

  function aim(next) {
    target = next;
    if (!frame) {
      lastTime = performance.now();
      frame = requestAnimationFrame(animate);
    }
  }

  function deform() {
    const [one, two] = fingers.values();
    const dx = one.x - one.startX;
    const dy = one.y - one.startY;
    const span = bounds.width;
    const x = two ? (dx + two.x - two.startX) / 2 : dx;
    const y = two ? (dy + two.y - two.startY) / 2 : dy;
    const axisX = two ? two.startX - one.startX : dx;
    const axisY = two ? two.startY - one.startY : dy;
    const length = Math.hypot(axisX, axisY);
    const u = length ? axisX / length : 1;
    const v = length ? axisY / length : 0;
    const delta = two ? Math.hypot(two.x - one.x, two.y - one.y) - length : length;
    const stretch = Math.tanh(delta / (span * .45));
    // Stretch along the drag/pinch axis, bulging across it under compression.
    const axial = stretch * (two ? (stretch < 0 ? .48 : .34) : .21);
    const cross = -.55 * axial;
    const press = preventCall ? 0 : -.055;
    const drag = two ? .055 : .105;
    aim([
      1 + press + axial * u * u + cross * v * v,
      (axial - cross) * u * v,
      1 + press + axial * v * v + cross * u * u,
      drag * Math.tanh(x / (span * .24)),
      drag * .68 * Math.tanh(y / (span * .24)),
      1 - Math.abs(stretch) * (stretch < 0 ? 1.15 : .64),
    ]);
  }

  // A second finger may land just outside the circular hit area.
  window.addEventListener('pointerdown', () => {
    if (fingers.size) preventCall = true;
  }, true);
  button.addEventListener('pointerdown', event => {
    if (phone.dataset.phase !== 'welcome' || event.button !== 0 || button.disabled) return;
    if (!fingers.size) {
      bounds = button.getBoundingClientRect();
      heldAt = event.timeStamp;
      preventCall = !event.isPrimary;
    }
    button.setPointerCapture(event.pointerId);
    const {clientX: x, clientY: y} = event;
    fingers.set(event.pointerId, {x, y, startX: x, startY: y});
    deform();
  });

  function track(event) {
    const point = fingers.get(event.pointerId);
    if (!point) return;
    point.x = event.clientX;
    point.y = event.clientY;
    if (Math.hypot(point.x - point.startX, point.y - point.startY) >= 8) preventCall = true;
    if (preventCall) deform();
  }
  button.addEventListener('pointermove', track);

  function release(event) {
    if (!fingers.has(event.pointerId)) return;
    if (event.type !== 'pointerup' || event.timeStamp - heldAt >= 450) preventCall = true;
    track(event);
    fingers.delete(event.pointerId);
    if (!fingers.size) aim(rest);
    else {
      for (const point of fingers.values()) {
        point.startX = point.x;
        point.startY = point.y;
      }
      deform();
    }
  }
  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
    button.addEventListener(type, release);
  }
  window.addEventListener('blur', () => {
    if (fingers.size) preventCall = true;
    reset();
  });
  button.addEventListener('contextmenu', event => event.preventDefault());
  button.addEventListener('click', event => {
    // Keyboard and assistive technology clicks have no tap sequence.
    if (event.detail && (preventCall || fingers.size)) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, true);
  return reset;
}
