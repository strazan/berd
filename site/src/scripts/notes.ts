const notes = document.querySelector<HTMLDialogElement>('[data-notes]');

if (notes) {
  for (const button of document.querySelectorAll<HTMLElement>('[data-open-notes]')) {
    button.addEventListener('click', () => {
      notes.showModal();
    });
  }

  notes.addEventListener('click', (event) => {
    const box = notes.getBoundingClientRect();
    const inside =
      event.clientX >= box.left &&
      event.clientX <= box.right &&
      event.clientY >= box.top &&
      event.clientY <= box.bottom;
    if (!inside) {
      notes.close();
    }
  });
}

for (const button of document.querySelectorAll<HTMLButtonElement>('[data-copy]')) {
  button.addEventListener('click', () => {
    const text = button.dataset['copy'] ?? '';
    navigator.clipboard.writeText(text).then(
      () => {
        button.textContent = 'Copied';
        window.setTimeout(() => {
          button.textContent = 'Copy';
        }, 1600);
      },
      () => undefined,
    );
  });
}
