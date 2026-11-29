export const replay = {
  speed: 4,
  skipping: false,
  reduced: window.matchMedia('(prefers-reduced-motion: reduce)').matches,
};

export function instant(): boolean {
  return replay.skipping || replay.reduced;
}

export function pause(milliseconds: number): Promise<void> {
  if (instant()) {
    return Promise.resolve();
  }
  return new Promise((resolve) => {
    const started = performance.now();
    const step = (now: number) => {
      if (instant() || now - started >= milliseconds) {
        resolve();
      } else {
        requestAnimationFrame(step);
      }
    };
    requestAnimationFrame(step);
  });
}

export function span(seconds: number, tick?: (elapsed: number) => void): Promise<void> {
  return new Promise((resolve) => {
    let elapsed = 0;
    let last = performance.now();
    const step = (now: number) => {
      elapsed = instant()
        ? seconds
        : Math.min(seconds, elapsed + ((now - last) / 1000) * replay.speed);
      last = now;
      tick?.(elapsed);
      if (elapsed >= seconds) {
        resolve();
      } else {
        requestAnimationFrame(step);
      }
    };
    requestAnimationFrame(step);
  });
}

export function tween(milliseconds: number, tick: (progress: number) => void): Promise<void> {
  return new Promise((resolve) => {
    const started = performance.now();
    const step = (now: number) => {
      const progress = instant() ? 1 : Math.min(1, (now - started) / milliseconds);
      tick(progress);
      if (progress >= 1) {
        resolve();
      } else {
        requestAnimationFrame(step);
      }
    };
    requestAnimationFrame(step);
  });
}

export function speedWords(): string {
  if (replay.reduced) {
    return 'shown at once';
  }
  return replay.speed === 1 ? 'replayed in real time' : `replayed ${replay.speed}× faster`;
}
