const list = document.querySelector<HTMLElement>('[data-tabs]');
const tabs = [...document.querySelectorAll<HTMLButtonElement>('[data-tab]')];
const panels = [...document.querySelectorAll<HTMLElement>('[data-panel]')];
const still = window.matchMedia('(prefers-reduced-motion: reduce)');

let chosen = false;

const show = (id: string, focus = false) => {
  for (const tab of tabs) {
    const on = tab.dataset['tab'] === id;
    tab.setAttribute('aria-selected', on ? 'true' : 'false');
    tab.tabIndex = on ? 0 : -1;
    if (on && focus) {
      tab.focus();
    }
  }
  for (const panel of panels) {
    panel.hidden = panel.dataset['panel'] !== id;
  }
};

const stopAuto = () => {
  list?.classList.remove('is-auto');
  for (const tab of tabs) {
    tab.classList.remove('is-seen');
  }
};

const choose = (id: string, focus = false) => {
  chosen = true;
  stopAuto();
  show(id, focus);
};

for (const [index, tab] of tabs.entries()) {
  tab.addEventListener('click', () => {
    choose(tab.dataset['tab'] ?? 'race');
  });

  tab.addEventListener('keydown', (event) => {
    const step = event.key === 'ArrowRight' ? 1 : event.key === 'ArrowLeft' ? -1 : 0;
    if (step === 0) {
      return;
    }
    event.preventDefault();
    const next = tabs[(index + step + tabs.length) % tabs.length];
    choose(next?.dataset['tab'] ?? 'race', true);
  });

  tab.querySelector('[data-tab-bar]')?.addEventListener('animationend', () => {
    if (!list?.classList.contains('is-auto') || tab.getAttribute('aria-selected') !== 'true') {
      return;
    }
    const next = tabs[index + 1];
    if (!next) {
      return;
    }
    tab.classList.add('is-seen');
    show(next.dataset['tab'] ?? 'race');
    if (index + 1 === tabs.length - 1) {
      stopAuto();
    }
  });
}

for (const link of document.querySelectorAll<HTMLElement>('[data-goto]')) {
  link.addEventListener('click', (event) => {
    event.preventDefault();
    choose(link.dataset['goto'] ?? 'race', true);
  });
}

document.addEventListener('race:start', () => {
  chosen = false;
  stopAuto();
  show('race');
});

document.addEventListener('race:done', () => {
  if (chosen || still.matches) {
    return;
  }
  show('race');
  list?.classList.add('is-auto');
});

show('race');
