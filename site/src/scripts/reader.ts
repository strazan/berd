const tab = document.querySelector<HTMLElement>('.tab');
const sheet = document.querySelector<HTMLElement>('.sheet');
const switcher = document.querySelector<HTMLElement>('.tab__switch');
const inputs = document.querySelectorAll<HTMLInputElement>('input[name="reader"]');
const rows = Array.from(document.querySelectorAll<HTMLElement>('.sheet__body .row'));

interface Anchor {
  row: HTMLElement;
  top: number;
}

let anchor: Anchor | null = null;

function remember(): void {
  if (!tab || !sheet || sheet.getBoundingClientRect().top > 0) {
    anchor = null;
    return;
  }
  const edge = tab.getBoundingClientRect().bottom;
  const row = rows.find((candidate) => candidate.getBoundingClientRect().bottom > edge);
  anchor = row ? { row, top: row.getBoundingClientRect().top } : null;
}

function restore(): void {
  if (!anchor) {
    return;
  }
  window.scrollBy({
    top: anchor.row.getBoundingClientRect().top - anchor.top,
    behavior: 'instant',
  });
  anchor = null;
}

switcher?.addEventListener('pointerdown', remember, { capture: true });
inputs.forEach((input) => {
  input.addEventListener('keydown', remember);
  input.addEventListener('change', restore);
});
