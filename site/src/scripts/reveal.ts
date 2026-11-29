const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');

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

const targets = document.querySelectorAll('[data-reveal], [data-reveal-class]');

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
  targets.forEach((target) => observer.observe(target));
} else {
  targets.forEach(show);
}
