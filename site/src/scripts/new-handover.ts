import { slide } from './spring';

const DONE_MS = 5000;
// A button can say these in its own words, in data-done and data-failed.
const DONE_LABEL = 'Copied. Paste it into your agent.';
const FAILED_LABEL = 'Not copied. Give your agent the address instead.';

// The brief is kept once in the page, as the markdown of /llms.txt
// (src/components/Brief.astro, rendered by each page with a copy button).
function briefText(): string {
  const source = document.getElementById('brief')?.textContent;
  if (!source) {
    return '';
  }
  try {
    const text: unknown = JSON.parse(source);
    return typeof text === 'string' ? text : '';
  } catch {
    return '';
  }
}

async function copy(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

// The label says what happened for a while, then goes back. The status beside
// the button says it once to a screen reader, and is emptied, not reset, so
// that going back is not read out.
//
// A new label is a cut, as each change of a letter is in the opening of the
// page: the button keeps its left edge, so that the new label starts where
// the old one did, and grows or shrinks on the right, taking along what
// stands beside it on its line. From there the line springs to where the page
// sets it, with the spring of the opening (scripts/spring.ts).
document.querySelectorAll<HTMLButtonElement>('button[data-copy]').forEach((button) => {
  const label = button.querySelector<HTMLElement>('[data-copy-label]');
  const row = button.parentElement;
  const status = row?.querySelector<HTMLElement>('[data-copy-status]');
  const idle = label?.textContent ?? '';
  let timer = 0;

  // What slides with the button: itself and what stands on its line, found
  // again at each change, since a longer label can send a neighbour to the
  // next line, which it reaches by a cut.
  let riders: HTMLElement[] = [];
  // The offsets that keep the line inside the margins (see within()). The
  // spring may swing further, as when a second change comes in the middle of
  // a slide and adds its speed: the line then stops at the margin.
  let least = -Infinity;
  let most = Infinity;
  const motion = slide((x) => {
    const at = Math.min(Math.max(x, least), most);
    const by = at ? `${String(at)}px 0` : '';
    for (const el of riders) {
      el.style.translate = by;
    }
  });
  function centre(el: Element): number {
    const box = el.getBoundingClientRect();
    return box.top + box.height / 2;
  }
  function say(text: string, alsoChange?: () => void): void {
    const before = button.getBoundingClientRect().left;
    if (label) {
      label.textContent = text;
    }
    alsoChange?.();
    const line = centre(button);
    const next = [...(row?.children ?? [button])].filter(
      (el): el is HTMLElement =>
        el instanceof HTMLElement &&
        el.getClientRects().length > 0 &&
        Math.abs(centre(el) - line) < 2,
    );
    for (const el of riders) {
      if (!next.includes(el)) {
        el.style.translate = '';
      }
    }
    riders = next;
    // Measured with the slide as it stands, so a change in the middle of one
    // goes on from where the button is.
    const by = before - button.getBoundingClientRect().left;
    const drawn = parseFloat(button.style.translate) || 0;
    motion.cut(within(drawn + by) - motion.offset);
  }

  // Where the slide may go: no further than keeps the line inside the margins
  // of the page, the same as the row's widest, so that a line that has grown
  // by a long label, or by the link shown when a copy fails, is never cut off
  // at the edge of the screen. The swing past rest of one slide stays inside
  // them too, as it is a third of the slide at most and the line rests
  // centred.
  function within(offset: number): number {
    least = -Infinity;
    most = Infinity;
    const room = row ? parseFloat(getComputedStyle(row).maxWidth) : Number.NaN;
    if (!riders.length || Number.isNaN(room)) {
      return offset;
    }
    const margin = (window.innerWidth - room) / 2;
    let left = Infinity;
    let right = -Infinity;
    for (const el of riders) {
      // Where it stands with no slide, as one that has just joined the line
      // has none yet.
      const shift = parseFloat(el.style.translate) || 0;
      const box = el.getBoundingClientRect();
      left = Math.min(left, box.left - shift);
      right = Math.max(right, box.right - shift);
    }
    least = margin - left;
    most = document.documentElement.clientWidth - margin - right;
    if (least > most) {
      // Wider than the margins allow: centred between them, and free to move.
      const centred = (least + most) / 2;
      least = -Infinity;
      most = Infinity;
      return centred;
    }
    return Math.min(Math.max(offset, least), most);
  }

  button.addEventListener('click', () => {
    const brief = briefText();
    const text = `${button.dataset.prompt ?? ''}\n\n---\n\n${brief}`;
    void (brief ? copy(text) : Promise.resolve(false)).then((copied) => {
      const said = copied
        ? (button.dataset.done ?? DONE_LABEL)
        : (button.dataset.failed ?? FAILED_LABEL);
      say(said, () => {
        button.classList.toggle('copy--done', copied);
        // Kept after the label goes back, so that a page can go on showing a
        // way to the instructions; the next copy that works clears it.
        row?.classList.toggle('handover--failed', !copied);
      });
      if (status) {
        // Emptied first, so that a second copy is read out too.
        status.textContent = '';
        window.requestAnimationFrame(() => {
          status.textContent = said;
        });
      }
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        say(idle, () => {
          button.classList.remove('copy--done');
        });
        if (status) {
          status.textContent = '';
        }
      }, DONE_MS);
    });
  });
});
