// The boxes of commands on /new/terminal. A click, a tap or a key on a line
// copies its command, and for a moment the line's prompt says how that went:
// a tick, or a cross where the copy failed. With a mouse, a small pill that
// says Copy stands in for the cursor over the boxes, and says Copied over the
// line it copied.

import { slide } from './spring';

const DONE_MS = 1400;
const IDLE = 'Copy';

const root = document.documentElement;
const status = document.querySelector<HTMLElement>('[data-command-status]');
const buttons = [...document.querySelectorAll<HTMLButtonElement>('button[data-command]')];

// The pill: a point that follows the pointer, and the label centred on it.
const cursor = document.createElement('div');
cursor.className = 'copy-cursor';
cursor.setAttribute('aria-hidden', 'true');
const label = document.createElement('span');
label.textContent = IDLE;
cursor.append(label);
document.body.append(cursor);

// A new label is a cut, as each change of a letter is in the opening of /new:
// the pill keeps its left edge, so that Copied starts where Copy did, and
// grows on the right; then it springs back to centre on the pointer, with the
// spring of the opening (scripts/spring.ts). Its widths are read unscaled, as
// it may be popping in.
const motion = slide((x) => {
  label.style.transform = x ? `translateX(${String(x)}px)` : '';
});
function say(text: string): void {
  const before = parseFloat(getComputedStyle(label).width);
  label.textContent = text;
  motion.cut((parseFloat(getComputedStyle(label).width) - before) / 2);
}

// The system's cursor is hidden over the boxes only while the pill shows,
// and the pill only follows a mouse.
function show(on: boolean): void {
  cursor.classList.toggle('copy-cursor--on', on);
  root.classList.toggle('copy-cursor-shown', on);
}

async function copy(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

// The line last copied, while it says so, and what the pill says over it;
// and the line the mouse is over, which is what the pill speaks of, however
// the copy was made: by the mouse, a key or a touch.
let copiedLine: HTMLButtonElement | null = null;
let copiedSaid = IDLE;
let hovered: HTMLButtonElement | null = null;
let timer = 0;

function sayOver(): void {
  say(hovered && hovered === copiedLine ? copiedSaid : IDLE);
}

function reset(): void {
  copiedLine = null;
  sayOver();
  for (const button of buttons) {
    button.classList.remove('command--done', 'command--failed');
  }
  if (status) {
    status.textContent = '';
  }
}

for (const button of buttons) {
  button.addEventListener('click', () => {
    const text = button.dataset.command ?? '';
    void copy(text).then((copied) => {
      copiedLine = button;
      copiedSaid = copied ? 'Copied' : 'Not copied';
      sayOver();
      for (const other of buttons) {
        other.classList.toggle('command--done', other === button && copied);
        other.classList.toggle('command--failed', other === button && !copied);
      }
      if (status) {
        // Emptied first, so that a second copy is read out too.
        status.textContent = '';
        window.requestAnimationFrame(() => {
          status.textContent = copied ? `Copied: ${text}` : 'Not copied';
        });
      }
      window.clearTimeout(timer);
      timer = window.setTimeout(reset, DONE_MS);
    });
  });
}

function place(event: PointerEvent): void {
  cursor.style.translate = `${String(event.clientX)}px ${String(event.clientY)}px`;
}

// Only a mouse moves the pill, shows it and hides it: a touch on a screen
// that also has a mouse leaves it be. A scroll that brings another line under
// a still mouse is told by pointerover alone.
for (const box of document.querySelectorAll<HTMLElement>('.commands')) {
  const follow = (event: PointerEvent): void => {
    if (event.pointerType !== 'mouse') {
      return;
    }
    const target = event.target instanceof Element ? event.target : null;
    hovered = target?.closest<HTMLButtonElement>('button[data-command]') ?? null;
    sayOver();
    place(event);
    show(true);
  };
  box.addEventListener('pointerenter', follow);
  box.addEventListener('pointerover', follow);
  box.addEventListener('pointermove', follow);
  box.addEventListener('pointerleave', (event) => {
    if (event.pointerType === 'mouse') {
      hovered = null;
      show(false);
    }
  });
}

export {};
