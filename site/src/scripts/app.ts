import * as chat from './chat';
import * as dock from './dock';
import { all, h, need } from './dom';
import { replay, speedWords } from './replay';
import * as scenes from './scenes';
import * as stage from './stage';

type Intent = 'render' | 'preview' | 'long' | 'station' | 'change' | 'away' | 'stop' | 'install';

const app = need<HTMLElement>('[data-app]');
const chips = need<HTMLElement>('[data-chips]');
const form = need<HTMLFormElement>('[data-ask]');
const input = need<HTMLInputElement>('[data-ask-input]');
const about = need<HTMLDialogElement>('[data-about]');
const speeds = all<HTMLButtonElement>('[data-speed]');

const prompts: Record<Intent, string> = {
  render: 'Render this on cloud GPUs. 15 cents at most.',
  preview: 'Show me frame 30.',
  long: 'Send a job that is too big.',
  station: 'Open a workstation.',
  change: 'Change the scene in it.',
  away: 'Walk away for ten minutes.',
  stop: 'Stop it.',
  install: 'How do I get berd?',
};

const words: [Intent, RegExp][] = [
  ['install', /install|brew|uv tool|setup|get berd|download|release/i],
  ['stop', /\bstop\b|\bdown\b/i],
  ['away', /walk|away|idle|forget|leave/i],
  ['change', /change|python|edit|move/i],
  ['preview', /preview|frame 30|look at a frame/i],
  ['long', /limit|too big|budget|250|long|cap|runaway/i],
  ['station', /workstation|\bup\b|window|live/i],
  ['render', /render|gpu|video|cloud|submit|snapshot/i],
];

const again: Partial<Record<Intent, string>> = {
  render: 'Render it again.',
  long: 'Send the big job again.',
  station: 'Open a workstation again.',
  preview: 'Show me frame 30 again.',
};

const state = {
  busy: false,
  station: false,
  changed: false,
  done: new Set<Intent>(),
};

function offered(): Intent[] {
  if (state.station) {
    return state.changed ? ['away', 'stop'] : ['change', 'away', 'stop'];
  }
  const list: Intent[] = state.done.has('render')
    ? ['render', 'preview', 'station', 'long', 'install']
    : ['render', 'station', 'long', 'install'];
  return [
    ...list.filter((intent) => !state.done.has(intent)),
    ...list.filter((intent) => state.done.has(intent)),
  ];
}

function wording(intent: Intent): string {
  return (state.done.has(intent) ? again[intent] : undefined) ?? prompts[intent];
}

function paintChips(): void {
  app.dataset['busy'] = state.busy ? 'true' : 'false';
  input.disabled = state.busy;
  if (state.busy) {
    const skip = h('button', { type: 'button', class: 'chip chip--skip' }, 'Skip to the end');
    skip.addEventListener('click', () => {
      replay.skipping = true;
    });
    chips.replaceChildren(skip);
    return;
  }
  chips.replaceChildren(
    ...offered().map((intent, index) => {
      const chip = h(
        'button',
        { type: 'button', class: 'chip', style: `--i: ${index}`, 'data-intent': intent },
        wording(intent),
      );
      chip.addEventListener('click', () => {
        void run(intent);
      });
      return chip;
    }),
  );
}

async function play(intent: Intent): Promise<void> {
  switch (intent) {
    case 'render':
      await scenes.render();
      await scenes.install(false);
      return;
    case 'preview':
      await scenes.preview();
      return;
    case 'long':
      await scenes.long();
      await scenes.install(false);
      return;
    case 'station':
      await scenes.station();
      state.station = true;
      state.changed = false;
      return;
    case 'change':
      await scenes.change();
      state.changed = true;
      return;
    case 'away':
      await scenes.away();
      state.station = false;
      await scenes.install(false);
      return;
    case 'stop':
      await scenes.stop();
      state.station = false;
      await scenes.install(false);
      return;
    case 'install':
      await scenes.install(true);
      return;
    default: {
      const unknown: never = intent;
      throw new Error(`Unknown intent: ${String(unknown)}`);
    }
  }
}

async function run(intent: Intent | null, typed?: string): Promise<void> {
  if (state.busy) {
    return;
  }
  state.busy = true;
  paintChips();
  chat.ask(typed ?? (intent ? wording(intent) : ''));
  try {
    if (intent && offered().includes(intent)) {
      await play(intent);
      state.done.add(intent);
    } else {
      await scenes.unknown();
    }
  } finally {
    state.busy = false;
    replay.skipping = false;
    paintChips();
    chat.scroll();
  }
}

function understand(text: string): Intent | null {
  const allowed = offered();
  for (const [intent, pattern] of words) {
    if (allowed.includes(intent) && pattern.test(text)) {
      return intent;
    }
  }
  return null;
}

function setSpeed(value: number): void {
  replay.speed = value;
  for (const pace of all<HTMLElement>('[data-pace]')) {
    pace.textContent = speedWords();
  }
  for (const button of speeds) {
    button.setAttribute(
      'aria-pressed',
      Number(button.dataset['speed']) === value ? 'true' : 'false',
    );
  }
}

async function begin(): Promise<void> {
  setSpeed(replay.speed);
  stage.start();
  dock.start();
  state.busy = true;
  paintChips();
  await scenes.intro();
  state.busy = false;
  replay.skipping = false;
  paintChips();
}

form.addEventListener('submit', (event) => {
  event.preventDefault();
  const text = input.value.trim();
  if (text === '' || state.busy) {
    return;
  }
  input.value = '';
  void run(understand(text), text);
});

for (const button of speeds) {
  button.addEventListener('click', () => {
    setSpeed(Number(button.dataset['speed']));
  });
}

for (const opener of all<HTMLButtonElement>('[data-about-open]')) {
  opener.addEventListener('click', () => {
    about.showModal();
  });
}

about.addEventListener('click', (event) => {
  if (event.target === about) {
    about.close();
  }
});

need<HTMLButtonElement>('[data-reset]').addEventListener('click', () => {
  window.location.reload();
});

need<HTMLElement>('[data-log]').addEventListener('click', (event) => {
  const button = (event.target as Element).closest<HTMLButtonElement>('[data-copy]');
  const text = button?.dataset['copy'];
  if (button && text) {
    void navigator.clipboard.writeText(text).then(() => {
      button.textContent = 'Copied';
    });
  }
});

void begin();
