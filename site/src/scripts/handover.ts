const DONE_MS = 5000;
const DONE_LABEL = 'Copied. Paste it to your agent.';
const FAILED_LABEL = 'Not copied. Open /llms.txt instead.';

function briefText(): string {
  const rows = document.querySelectorAll('.sheet__body .row__text');
  return `${Array.from(rows, (row) => row.textContent).join('\n')}\n`;
}

async function copy(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

document.querySelectorAll<HTMLButtonElement>('button[data-copy]').forEach((button) => {
  const label = button.querySelector<HTMLElement>('[data-copy-label]');
  const idle = label?.textContent ?? '';
  let timer = 0;
  button.addEventListener('click', () => {
    const text = `${button.dataset.prompt ?? ''}\n\n---\n\n${briefText()}`;
    void copy(text).then((copied) => {
      if (!label) {
        return;
      }
      label.textContent = copied ? DONE_LABEL : FAILED_LABEL;
      button.dataset.done = '';
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        label.textContent = idle;
        delete button.dataset.done;
      }, DONE_MS);
    });
  });
});
