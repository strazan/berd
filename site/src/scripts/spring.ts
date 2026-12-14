// The spring of /new. The opening springs its letters with it
// (scripts/intro.ts), and the buttons whose label changes spring with it
// after (scripts/new-handover.ts, scripts/commands.ts), so that the page moves
// one way throughout.
//
// After a "Type in motion" GIF: every change of a letter is a cut, on a
// steady beat, and what moves after a cut springs. Measured from the GIF,
// the spring overshoots by about a third and settles in about a quarter of a
// second: a damping ratio of 0.33 and a period of 0.245s. Here it keeps the
// overshoot and is a third slower, a period of 0.33s.

export interface Spring {
  omega: number;
  zeta: number;
}

export const LETTERS: Spring = { omega: 19, zeta: 0.33 };

// One step of a damped spring towards target, semi-implicitly, so that it
// stays stable at any frame rate.
export function settle(
  position: number,
  velocity: number,
  target: number,
  spring: Spring,
  dt: number,
): [number, number] {
  const acceleration =
    -spring.omega * spring.omega * (position - target) - 2 * spring.zeta * spring.omega * velocity;
  const next = velocity + acceleration * dt;
  return [position + next * dt, next];
}

// The longest step the spring takes, and the longest gap between frames it
// makes up: after a longer one, as when the page was out of sight, it goes on
// from where it was.
const STEP = 1 / 240;
const LONGEST = 0.064;

export interface Slide {
  // Where it is now, in pixels from rest.
  readonly offset: number;
  // A cut: it is put this far from where it is now, and springs back to rest
  // from there, keeping the speed it had.
  cut(by: number): void;
}

// An offset in pixels that springs back to 0, drawn by draw on each frame
// until it is still. For a reader who asks for less motion there is no
// spring: the cut is all there is.
export function slide(draw: (offset: number) => void, spring: Spring = LETTERS): Slide {
  const still = window.matchMedia('(prefers-reduced-motion: reduce)');
  let x = 0;
  let v = 0;
  let last = 0;
  let running = false;

  function frame(now: number): void {
    let dt = Math.min(Math.max(now - last, 0) / 1000, LONGEST);
    last = now;
    while (dt > 0) {
      const h = Math.min(STEP, dt);
      [x, v] = settle(x, v, 0, spring, h);
      dt -= h;
    }
    if (Math.abs(x) < 0.05 && Math.abs(v) < 1) {
      x = 0;
      v = 0;
      running = false;
      draw(0);
      return;
    }
    draw(x);
    window.requestAnimationFrame(frame);
  }

  return {
    get offset() {
      return x;
    },
    cut(by) {
      if (still.matches || !by) {
        return;
      }
      x += by;
      draw(x);
      if (!running) {
        running = true;
        last = performance.now();
        window.requestAnimationFrame(frame);
      }
    },
  };
}
