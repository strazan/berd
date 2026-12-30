import { sound } from './clicks';

// A tap only unlocks audio on release. The intro uses the same audio context.
for (const type of ['pointerdown', 'pointerup', 'touchend', 'keydown']) {
  window.addEventListener(type, sound.wake, { passive: true });
}

for (const control of document.querySelectorAll<HTMLElement>('button, a[href], summary')) {
  control.addEventListener('pointerenter', (event) => {
    if (event.pointerType !== 'touch' && !event.buttons) {
      sound.play('hover');
    }
  });
  // One activation per click, including keyboard and touchscreen presses.
  control.addEventListener('click', () => sound.play('press'));
}

// Restrict the custom menu to the logo. WebKit sends contextmenu before
// pointerup, so dismiss on a new press, never the release that opened it.
const notice = document.querySelector<HTMLElement>('#logo-notice');
if (notice) {
  for (const mark of document.querySelectorAll<HTMLElement>('.name, .intro-word')) {
    mark.addEventListener('contextmenu', (event) => {
      event.preventDefault();
      notice.hidden = false;
      const bounds = mark.getBoundingClientRect();
      const top = bounds.height ? bounds.bottom : event.clientY;
      notice.style.top = Math.min(top + 6, window.innerHeight - notice.offsetHeight - 8) + 'px';
    });
  }

  const dismiss = (): void => {
    notice.hidden = true;
  };
  document.addEventListener('pointerdown', (event) => {
    if (event.target !== notice) dismiss();
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' || event.key === 'Tab') dismiss();
  });
  window.addEventListener('scroll', dismiss, { passive: true });
  window.addEventListener('resize', dismiss);
}
