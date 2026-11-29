const RESET_MS = 1600;

document.querySelectorAll<HTMLButtonElement>('button[data-copy]').forEach((button) => {
  const label = button.textContent;
  button.addEventListener('click', () => {
    const text = button.dataset.copy;
    if (!text) {
      return;
    }
    navigator.clipboard
      .writeText(text)
      .then(() => {
        button.textContent = 'Copied';
        window.setTimeout(() => {
          button.textContent = label;
        }, RESET_MS);
      })
      .catch(() => undefined);
  });
});
