const READ_AT = 0.5;

interface Mark {
  line: number;
  top: number;
}

function startRuler(ruler: HTMLElement): void {
  const counter = document.querySelector<HTMLElement>('[data-ruler-line]');
  const rows = Array.from(document.querySelectorAll<HTMLElement>('.letter .row[data-n]'));
  const keys = Array.from(ruler.querySelectorAll<HTMLAnchorElement>('a[data-first]'));
  const total = rows.length;
  if (!counter || total < 2) {
    return;
  }

  let marks: Mark[] = [];
  let queued = false;
  let shown = 0;

  const measure = (): void => {
    marks = rows.map((row) => ({
      line: Number(row.dataset.n),
      top: row.getBoundingClientRect().top + window.scrollY,
    }));
    update();
  };

  const lineAt = (y: number): number => {
    let line = 1;
    for (const mark of marks) {
      if (mark.top > y) {
        break;
      }
      line = mark.line;
    }
    return line;
  };

  const update = (): void => {
    queued = false;
    const line = lineAt(window.scrollY + window.innerHeight * READ_AT);
    if (line === shown) {
      return;
    }
    shown = line;
    ruler.style.setProperty('--at', ((line - 1) / (total - 1)).toFixed(4));
    counter.textContent = `line ${String(line).padStart(3, '0')}/${String(total)}`;
    let current: HTMLAnchorElement | undefined;
    for (const key of keys) {
      if (Number(key.dataset.first) <= line) {
        current = key;
      }
      key.classList.remove('is-current');
    }
    current?.classList.add('is-current');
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

const ruler = document.querySelector<HTMLElement>('[data-ruler]');
if (ruler) {
  startRuler(ruler);
}
