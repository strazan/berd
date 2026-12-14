// The opening of /new: the name is typed in behind a cursor, a capital walks
// along it to the C, and the name then flies to its place at the top of the
// page as the page comes up behind it.
//
// After a "Type in motion" GIF: every change of a letter is a cut, on a
// steady beat, and what moves after a cut springs, with the spring of the
// page (scripts/spring.ts). Each cut clicks, softly (scripts/clicks.ts).

import { sounds, type Click } from './clicks';
import { LETTERS, settle, type Spring } from './spring';

// The GIF's beat is 40ms; the intro runs a little slower.
const BEAT = 46;
const LANDING: Spring = { omega: 14, zeta: 0.75 };

// The name, as the page has it at the end, and the cursor it is typed behind.
const NAME = 'berdCloud';
const CURSOR = '>';

// Nudges, in em of the intro's text. A typed letter brings the word in a
// little low; a new capital throws it up a little, the last one more. A throw
// is a speed in em per radian of the spring, so that it rises as high however
// fast the spring is: about two thirds of the throw.
const TYPED_DROP = 0.025;
const CAPITAL_THROW = 0.047;
const LAST_THROW = 0.086;
const CURSOR_ENTRY = { x: 0.05, y: 0.02 };

// After this long the page is shown as it is, without an intro: the stylesheet
// takes the cover away then too, in case this script never runs.
const TOO_LATE_MS = 2500;

// The name waits for the page to load before it lands, but not for longer than
// this after it would have landed.
const LOAD_WAIT_MS = 800;

// When the heading is out of sight, as when the reader has scrolled, the cover
// fades in this long instead, and is gone a little after.
const FADE_MS = 360;

// The opening plays once a session: this is kept in sessionStorage once it has
// started, and the page's own first script hides the cover on a later visit
// (src/pages/new.astro).
const SEEN = 'berd-intro';

function remember(): void {
  try {
    sessionStorage.setItem(SEEN, '1');
  } catch {
    // Without storage the opening plays again next time.
  }
}

interface Step {
  beat: number;
  glyphs: [id: string, text: string][];
  drop?: number;
  kick?: number;
  click: Click;
}

interface Glyph {
  id: string;
  text: string;
  el: HTMLSpanElement;
  x: number;
  vx: number;
  tx: number;
  y: number;
  vy: number;
  w: number;
  fresh: boolean;
}

function timeline(): Step[] {
  const lower = NAME.toLowerCase();
  const letters = (upTo: number, capital = -1): [string, string][] =>
    [...lower.slice(0, upTo)].map((ch, i) => [`l${i}`, i === capital ? ch.toUpperCase() : ch]);
  const steps: Step[] = [{ beat: 3, glyphs: [['cursor', CURSOR]], click: 'cursor' }];
  // Typed, a letter every other beat, the cursor pushed along.
  for (let i = 1; i <= lower.length; i++) {
    steps.push({
      beat: 5 + 2 * i,
      glyphs: [...letters(i), ['cursor', CURSOR]],
      drop: TYPED_DROP,
      click: 'key',
    });
  }
  // The cursor goes, and a capital walks from the first letter to the C, a
  // letter every third beat.
  const last = NAME.search(/[A-Z]/);
  for (let i = 0; i <= last; i++) {
    steps.push({
      beat: 26 + 3 * i,
      glyphs: letters(lower.length, i),
      kick: i === last ? LAST_THROW : CAPITAL_THROW,
      click: i === last ? 'last' : 'capital',
    });
  }
  return steps;
}

function play(intro: HTMLElement, name: HTMLElement, word: HTMLElement, paper: HTMLElement): void {
  const root = document.documentElement;

  // Positions come from the name's own type, at the size the page sets it,
  // scaled up: so that the intro lands on the heading letter for letter.
  const probe = name.cloneNode(false) as HTMLElement;
  probe.removeAttribute('id');
  probe.setAttribute('aria-hidden', 'true');
  probe.style.cssText =
    'position:absolute;left:0;top:0;visibility:hidden;white-space:pre;width:auto;margin:0';
  document.body.append(probe);
  const unit = parseFloat(getComputedStyle(name).fontSize);
  const size = Math.min(Math.max(0.085 * window.innerWidth, 36), 150);
  const scale = size / unit;
  probe.textContent = NAME;
  const height = probe.getBoundingClientRect().height * scale;
  word.style.fontSize = `${size}px`;
  word.style.lineHeight = `${height}px`;

  // Where each letter of a text starts, and how wide the text is, in pixels of
  // the intro. The heading's size is read each time, so that a window resized
  // while the name is typed does not pull its letters apart.
  function measure(text: string): { starts: number[]; width: number } {
    probe.textContent = text;
    const k = size / parseFloat(getComputedStyle(probe).fontSize);
    const node = probe.firstChild;
    const box = probe.getBoundingClientRect();
    const starts: number[] = [];
    const range = document.createRange();
    for (let i = 0; i < text.length; i++) {
      if (node) {
        range.setStart(node, i);
        range.setEnd(node, i + 1);
      }
      starts.push((range.getBoundingClientRect().left - box.left) * k);
    }
    return { starts, width: box.width * k };
  }

  // Where the baseline of an element's text is on the screen, from a mark set
  // on it for a moment.
  function baseline(el: HTMLElement): number {
    const mark = document.createElement('i');
    mark.style.cssText = 'display:inline-block;width:0;height:0;vertical-align:baseline';
    el.append(mark);
    const top = mark.getBoundingClientRect().top;
    mark.remove();
    return top;
  }

  const steps = timeline();
  const whole = (steps.at(-1)?.beat ?? 0) * BEAT;
  const glyphs: Glyph[] = [];
  let next = 0;
  // The flight: its progress p and speed v, and where the name goes, taken
  // again each frame from where the heading is (see aim()).
  let landing: {
    p: number;
    v: number;
    dx: number;
    dy: number;
    k: number;
    rest: number;
    unit: number;
    base: number;
  } | null = null;
  let leaving = false;
  // Whether the name has reached the heading yet, which it clicks as it does.
  let arrived = false;
  const sound = sounds();
  let start = 0;
  let last = 0;
  let loaded = document.readyState === 'complete';
  const onLoad = (): void => {
    loaded = true;
  };
  if (!loaded) {
    window.addEventListener('load', onLoad, { once: true });
  }

  function apply(step: Step): void {
    const text = step.glyphs.map(([, t]) => t).join('');
    const { starts, width } = measure(text);
    const cursor = glyphs.find((g) => g.id === 'cursor');
    const kept = new Map(glyphs.map((g) => [g.id, g]));
    const order: Glyph[] = step.glyphs.map(([id, t], i) => {
      let g = kept.get(id);
      if (!g) {
        const el = document.createElement('span');
        word.append(el);
        g = { id, text: '', el, x: 0, vx: 0, tx: 0, y: 0, vy: 0, w: 0, fresh: true };
      }
      const at = starts[i] ?? 0;
      const w = (starts[i + 1] ?? width) - at;
      // A letter that changes is cut about its own middle, so that its
      // neighbours spring away from it on both sides.
      if (g.text !== t) {
        if (!g.fresh) {
          g.x += (g.w - w) / 2;
        }
        g.text = t;
        g.el.textContent = t;
      }
      g.tx = at - width / 2;
      g.w = w;
      kept.delete(id);
      return g;
    });
    // What is not in the new text is cut.
    for (const g of kept.values()) {
      g.el.remove();
    }
    // New letters come in beside their left neighbour as it stands now, and
    // push the cursor along: then everything springs to the new, centred
    // places. A new letter joins the word moving as its neighbour moves, so
    // that the word springs as one and does not run into itself.
    const join = (g: Glyph, from: Glyph, dx: number): void => {
      g.x = from.x + dx;
      g.vx = from.vx;
      g.y = from.y;
      g.vy = from.vy;
    };
    let previous: Glyph | null = null;
    for (const g of order) {
      const pushed = g === cursor && order.some((o) => o.fresh && o !== g);
      if (g.fresh || pushed) {
        if (previous) {
          join(g, previous, g.tx - previous.tx);
        } else if (cursor) {
          join(g, cursor, 0);
        } else {
          g.x = g.tx + CURSOR_ENTRY.x * size;
          g.y = CURSOR_ENTRY.y * size;
        }
      }
      previous = g;
    }
    for (const g of order) {
      g.fresh = false;
      if (step.drop) {
        g.y += step.drop * size;
      }
      if (step.kick) {
        g.vy -= step.kick * size * LETTERS.omega;
      }
    }
    glyphs.splice(0, glyphs.length, ...order);
    word.append(...order.map((g) => g.el));
  }

  // As the name lands, whatever spring is left in its letters fades out with
  // the flight, so that it arrives as the heading is set and nothing jumps
  // when the heading takes over.
  function draw(): void {
    const left = landing ? 1 - Math.min(Math.max(landing.p, 0), 1) : 1;
    for (const g of glyphs) {
      const x = g.tx + (g.x - g.tx) * left;
      g.el.style.transform = `translate3d(${x}px, ${g.y * left - height / 2}px, 0)`;
    }
    if (landing) {
      const { p, dx, dy, k } = landing;
      word.style.transform = `translate3d(${dx * p}px, ${dy * p}px, 0) scale(${k ** p})`;
    }
  }

  // The steps due by a time, or all of them, are taken in order. Steps taken
  // as they come click; steps taken together, as on a skip, do not, and late
  // frames click once.
  function catchUp(until = Infinity, heard = false): void {
    let click: Click | null = null;
    for (let step = steps[next]; step && step.beat * BEAT <= until; step = steps[next]) {
      apply(step);
      click = step.click;
      next += 1;
    }
    if (heard && click) {
      sound.play(click);
    }
  }

  function onScreen(box: DOMRect): boolean {
    return box.bottom > 0 && box.top < window.innerHeight;
  }

  // Where the flight ends, from where the heading is now: its centre across,
  // and its baseline down, so that the name's baseline lands on the heading's
  // and nothing ticks when the heading takes over. The heading moves when the
  // page is scrolled and changes size when the window does, so this is taken
  // again each frame of the flight; the baseline is found again only when the
  // heading's size has changed. Returns false once the heading is out of
  // sight.
  function aim(): boolean {
    if (!landing) {
      return false;
    }
    const target = name.getBoundingClientRect();
    if (!onScreen(target)) {
      return false;
    }
    const unitNow = parseFloat(getComputedStyle(name).fontSize);
    if (unitNow !== landing.unit) {
      landing.unit = unitNow;
      landing.base = baseline(name) - target.top;
    }
    // The name's letters are placed from the centre of the cover.
    const cover = intro.getBoundingClientRect();
    const ox = cover.left + cover.width / 2;
    const oy = cover.top + cover.height / 2;
    landing.k = unitNow / size;
    landing.dx = target.left + target.width / 2 - ox;
    landing.dy = target.top + landing.base - oy - landing.k * landing.rest;
    return true;
  }

  function land(): void {
    if (landing || leaving || !intro.isConnected) {
      return;
    }
    // A skip is a cut: if steps were still to come, the name appears whole and
    // still, and flies from there. Otherwise what spring is left fades out
    // with the flight.
    const behind = next < steps.length;
    catchUp();
    if (behind) {
      for (const g of glyphs) {
        g.x = g.tx;
        g.y = 0;
        g.vx = 0;
        g.vy = 0;
      }
    }
    root.classList.add('intro-reveal');
    paper.classList.add('intro-paper--gone');
    // A letter's baseline at rest, from the centre of the cover, in pixels of
    // the intro: the same for every letter, so the first one is asked.
    const span = glyphs[0]?.el;
    const rest = span ? baseline(span) - span.getBoundingClientRect().top - height / 2 : 0;
    landing = { p: 0, v: 0, dx: 0, dy: 0, k: 1, rest, unit: Number.NaN, base: 0 };
    if (!aim()) {
      leave();
    }
  }

  // With the heading out of sight there is nowhere to fly to: the cover fades,
  // and the page comes up behind it. The cover keeps taking the pointer until
  // it is gone, so that a tap that ends the intro does not also press what is
  // under it.
  function leave(): void {
    if (leaving) {
      return;
    }
    leaving = true;
    removeEventListeners();
    intro.style.transition = `opacity ${String(FADE_MS)}ms cubic-bezier(0.2, 0, 0, 1)`;
    intro.style.opacity = '0';
    window.setTimeout(finish, FADE_MS + 40);
  }

  function finish(): void {
    root.classList.remove('has-intro', 'intro-reveal');
    intro.remove();
    probe.remove();
    removeEventListeners();
    window.removeEventListener('load', onLoad);
    sound.close();
  }

  // Any touch, click, key or scroll ends the intro. The cover stays over the
  // page until the name has landed, so the same tap does not reach a button.
  function skip(): void {
    land();
  }
  const skipOn = ['pointerdown', 'keydown', 'wheel', 'touchstart'] as const;
  // A click, a tap or a key also lets the page make sound, so that the landing
  // is heard. A tap counts only once it ends, so its end is listened for too.
  function wake(): void {
    sound.wake();
  }
  const wakeOn = ['pointerdown', 'pointerup', 'touchend', 'keydown'] as const;
  function removeEventListeners(): void {
    for (const type of skipOn) {
      window.removeEventListener(type, skip);
    }
    for (const type of wakeOn) {
      window.removeEventListener(type, wake);
    }
  }
  for (const type of wakeOn) {
    window.addEventListener(type, wake, { passive: true });
  }
  for (const type of skipOn) {
    window.addEventListener(type, skip, { passive: true });
  }

  const STEP = 1 / 240;
  function frame(now: number): void {
    if (!intro.isConnected || leaving) {
      return;
    }
    if (!start) {
      start = now;
      last = now;
    }
    // If the page was out of sight and frames stopped, the intro waits for it
    // and goes on where it was.
    if (now - last > 250) {
      start += now - last;
      last = now;
    }
    const elapsed = now - start;
    if (!landing) {
      catchUp(elapsed, true);
    }
    // The name is held for a moment once it is whole, and lands once the page
    // has loaded, or a little later at the most.
    const held = whole + 15 * BEAT;
    if (
      !landing &&
      next >= steps.length &&
      elapsed >= held &&
      (loaded || elapsed >= held + LOAD_WAIT_MS)
    ) {
      land();
      if (leaving) {
        return;
      }
    }
    let dt = Math.min((now - last) / 1000, 0.064);
    last = now;
    while (dt > 0) {
      const h = Math.min(STEP, dt);
      for (const g of glyphs) {
        [g.x, g.vx] = settle(g.x, g.vx, g.tx, LETTERS, h);
        [g.y, g.vy] = settle(g.y, g.vy, 0, LETTERS, h);
      }
      if (landing) {
        [landing.p, landing.v] = settle(landing.p, landing.v, 1, LANDING, h);
      }
      dt -= h;
    }
    if (landing && !aim()) {
      leave();
      return;
    }
    if (landing && !arrived && landing.p >= 1) {
      arrived = true;
      sound.play('land');
    }
    draw();
    if (landing && Math.abs(1 - landing.p) < 0.001 && Math.abs(landing.v) < 0.01) {
      landing.p = 1;
      draw();
      finish();
      return;
    }
    window.requestAnimationFrame(frame);
  }

  root.classList.add('has-intro');
  intro.classList.add('intro--running');
  window.requestAnimationFrame(frame);
}

const intro = document.querySelector<HTMLElement>('.intro');
const heading = document.querySelector<HTMLElement>('.name');
const word = intro?.querySelector<HTMLElement>('.intro-word');
const paper = intro?.querySelector<HTMLElement>('.intro-paper');
const still = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
const seen = document.documentElement.classList.contains('intro-seen');
if (intro && heading && word && paper) {
  if (still || seen || performance.now() > TOO_LATE_MS) {
    intro.remove();
  } else {
    // The type is measured, so it waits for the fonts, but not for long.
    void Promise.race([document.fonts.ready, new Promise((r) => setTimeout(r, 300))]).then(() => {
      if (performance.now() > TOO_LATE_MS) {
        intro.remove();
      } else {
        remember();
        play(intro, heading, word, paper);
      }
    });
  }
} else {
  intro?.remove();
}

export {};
