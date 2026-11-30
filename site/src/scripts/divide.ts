import { site } from '../config';

const WIDE = '(min-width: 64rem)';
const STEP = 2;
const LEAP = 10;

const root = document.documentElement;
const wide = window.matchMedia(WIDE);
const heads = document.querySelector<HTMLElement>('.heads');
const pairs = Array.from(document.querySelectorAll<HTMLElement>('[data-pair]'));
const divide = document.querySelector<HTMLElement>('[data-divide]');

interface Bounds {
  least: number;
  most: number;
}

function setting(name: string): number {
  return Number.parseFloat(getComputedStyle(root).getPropertyValue(name));
}

function bounds(): Bounds {
  const rem = Number.parseFloat(getComputedStyle(root).fontSize);
  const least = Math.min(50, (setting('--least') * rem * 100) / root.clientWidth);
  return { least, most: 100 - least };
}

function within(split: number): number {
  const { least, most } = bounds();
  return Math.min(most, Math.max(least, split));
}

function keepPlace(change: () => void): void {
  const bar = heads?.offsetHeight ?? 0;
  const anchor = pairs.find((pair) => pair.getBoundingClientRect().bottom > bar + 1);
  const before = anchor?.getBoundingClientRect();
  change();
  if (!anchor || !before) {
    return;
  }
  const after = anchor.getBoundingClientRect();
  const read = before.top < bar ? (bar - before.top) / before.height : 0;
  const target = before.top < bar ? bar - read * after.height : before.top;
  window.scrollBy({ top: after.top - target, behavior: 'instant' });
}

function describe(element: HTMLElement): void {
  const { least, most } = bounds();
  const human = Math.round(within(setting('--split')));
  element.setAttribute('aria-valuemin', String(Math.round(least)));
  element.setAttribute('aria-valuemax', String(Math.round(most)));
  element.setAttribute('aria-valuenow', String(human));
  element.setAttribute(
    'aria-valuetext',
    `Your side ${String(human)}%, your agent's side ${String(100 - human)}%`,
  );
}

function setSplit(element: HTMLElement, split: number | null): void {
  keepPlace(() => {
    if (split === null) {
      root.style.removeProperty('--split');
    } else {
      root.style.setProperty('--split', within(split).toFixed(3));
    }
  });
  describe(element);
}

function remember(): void {
  const chosen = root.style.getPropertyValue('--split');
  try {
    if (chosen) {
      localStorage.setItem(site.splitStore, chosen);
    } else {
      localStorage.removeItem(site.splitStore);
    }
  } catch {
    return;
  }
}

function asked(event: KeyboardEvent): number | null | undefined {
  const now = within(setting('--split'));
  const step = event.shiftKey ? LEAP : STEP;
  const { least, most } = bounds();
  const answers: Record<string, number | null> = {
    ArrowLeft: now - step,
    ArrowRight: now + step,
    Home: least,
    End: most,
    Enter: null,
  };
  return answers[event.key];
}

function follow(element: HTMLElement): void {
  let waiting = 0;
  let x = 0;

  const move = (event: PointerEvent): void => {
    x = event.clientX;
    if (waiting) {
      return;
    }
    waiting = requestAnimationFrame(() => {
      waiting = 0;
      setSplit(element, (x / root.clientWidth) * 100);
    });
  };

  const end = (event: PointerEvent): void => {
    element.removeEventListener('pointermove', move);
    root.classList.remove('is-dividing');
    if (element.hasPointerCapture(event.pointerId)) {
      element.releasePointerCapture(event.pointerId);
    }
    remember();
  };

  element.addEventListener('pointerdown', (event) => {
    if (event.button !== 0 || !wide.matches) {
      return;
    }
    element.setPointerCapture(event.pointerId);
    root.classList.add('is-dividing');
    element.addEventListener('pointermove', move);
  });
  element.addEventListener('pointerup', end);
  element.addEventListener('pointercancel', end);

  element.addEventListener('dblclick', () => {
    setSplit(element, null);
    remember();
  });

  element.addEventListener('keydown', (event) => {
    const split = asked(event);
    if (split === undefined) {
      return;
    }
    event.preventDefault();
    setSplit(element, split);
    remember();
  });
}

if (divide) {
  const element = divide;
  follow(element);
  describe(element);
  window.addEventListener('resize', () => {
    describe(element);
  });
}
