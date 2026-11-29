interface Key {
  link: HTMLAnchorElement;
  item: HTMLElement;
  section: HTMLElement;
  at: number;
}

function startTimeline(root: HTMLElement): void {
  const track = root.querySelector<HTMLElement>('.timeline__track');
  const frame = root.querySelector<HTMLElement>('[data-timeline-frame]');
  const lastFrame = Number(root.dataset.lastFrame);
  if (!track || !frame || !Number.isFinite(lastFrame)) {
    return;
  }

  const keys: Key[] = [];
  root.querySelectorAll<HTMLAnchorElement>('a[data-timeline-key]').forEach((link) => {
    const section = document.getElementById(link.hash.slice(1));
    const item = link.parentElement;
    if (section && item) {
      keys.push({ link, item, section, at: 0 });
    }
  });

  let range = 1;
  let queued = false;
  let shownFrame = -1;
  let current: Key | undefined;

  const update = (): void => {
    queued = false;
    const progress = Math.min(1, Math.max(0, window.scrollY / range));
    root.style.setProperty('--p', progress.toFixed(4));
    const number = 1 + Math.round(progress * (lastFrame - 1));
    if (number !== shownFrame) {
      shownFrame = number;
      frame.textContent = String(number);
    }
    let next: Key | undefined;
    for (const key of keys) {
      if (key.at <= progress + 0.004) {
        next = key;
      }
    }
    if (next !== current) {
      current?.link.classList.remove('is-current');
      current?.link.removeAttribute('aria-current');
      next?.link.classList.add('is-current');
      next?.link.setAttribute('aria-current', 'true');
      current = next;
    }
  };

  const measure = (): void => {
    range = Math.max(1, document.documentElement.scrollHeight - window.innerHeight);
    root.style.setProperty('--w', `${track.clientWidth}px`);
    for (const key of keys) {
      const top = key.section.getBoundingClientRect().top + window.scrollY;
      key.at = Math.min(1, Math.max(0, top / range));
      key.item.style.setProperty('--at', key.at.toFixed(4));
    }
    update();
  };

  const queue = (): void => {
    if (!queued) {
      queued = true;
      requestAnimationFrame(update);
    }
  };

  window.addEventListener('scroll', queue, { passive: true });
  window.addEventListener('resize', measure);
  new ResizeObserver(measure).observe(document.body);
  measure();
}

const timeline = document.querySelector<HTMLElement>('[data-timeline]');
if (timeline) {
  startTimeline(timeline);
}
