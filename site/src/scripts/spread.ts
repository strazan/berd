const WIDE = '(min-width: 64rem)';
const STICK_MARGIN = 24;

const wide = window.matchMedia(WIDE);
const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
const heads = document.querySelector<HTMLElement>('.heads');
const pairs = Array.from(document.querySelectorAll<HTMLElement>('[data-pair]'));
const sides = Array.from(document.querySelectorAll<HTMLElement>('.pair__side'));
const flips = Array.from(document.querySelectorAll<HTMLInputElement>('.pair__flip'));

function stick(): void {
  const bar = heads?.offsetHeight ?? 0;
  for (const side of sides) {
    if (!wide.matches) {
      side.style.removeProperty('--stick');
      continue;
    }
    const top = Math.min(bar, window.innerHeight - side.offsetHeight - STICK_MARGIN);
    side.style.setProperty('--stick', `${String(top)}px`);
  }
}

stick();
window.addEventListener('resize', stick);
wide.addEventListener('change', stick);
if ('ResizeObserver' in window) {
  const observer = new ResizeObserver(stick);
  sides.forEach((side) => observer.observe(side));
}

function countUp(element: HTMLElement): void {
  const target = Number(element.dataset.countTo);
  const duration = Number(element.dataset.countMs);
  if (!Number.isFinite(target) || !Number.isFinite(duration) || reduced.matches) {
    return;
  }
  const startedAt = performance.now();
  const step = (now: number): void => {
    const progress = Math.min(1, (now - startedAt) / duration);
    element.textContent = String(Math.floor(target * progress));
    if (progress < 1) {
      requestAnimationFrame(step);
    }
  };
  requestAnimationFrame(step);
}

function show(element: Element): void {
  element.classList.add('is-in');
  element.querySelectorAll<HTMLElement>('[data-count-to]').forEach(countUp);
}

const seen = document.querySelectorAll('[data-seen]');
if ('IntersectionObserver' in window) {
  const observer = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          show(entry.target);
          observer.unobserve(entry.target);
        }
      }
    },
    { rootMargin: '0px 0px -12% 0px', threshold: 0.12 },
  );
  seen.forEach((target) => observer.observe(target));
} else {
  seen.forEach(show);
}

const switcher = document.querySelector<HTMLElement>('[data-switch]');
const faces = Array.from(switcher?.querySelectorAll<HTMLButtonElement>('[data-face]') ?? []);

function reflect(): void {
  const agents = flips.filter((flip) => flip.checked).length;
  for (const face of faces) {
    const all = face.dataset.face === 'agent' ? agents === flips.length : agents === 0;
    face.setAttribute('aria-pressed', String(all));
  }
  document.documentElement.dataset.reader =
    agents === flips.length ? 'agent' : agents === 0 ? 'human' : 'both';
}

function turnAll(toAgent: boolean): void {
  const bar = heads?.offsetHeight ?? 0;
  const anchor = pairs.find((pair) => pair.getBoundingClientRect().bottom > bar + 1);
  const before = anchor?.getBoundingClientRect().top ?? 0;
  for (const flip of flips) {
    flip.checked = toAgent;
  }
  reflect();
  if (anchor) {
    const top = anchor.getBoundingClientRect().top;
    const move = before < bar ? top - bar : top - before;
    window.scrollBy({ top: move, behavior: 'instant' });
  }
}

if (switcher) {
  switcher.hidden = false;
  faces.forEach((face) => {
    face.addEventListener('click', () => {
      turnAll(face.dataset.face === 'agent');
    });
  });
  flips.forEach((flip) => {
    flip.addEventListener('change', reflect);
  });
  reflect();
}
