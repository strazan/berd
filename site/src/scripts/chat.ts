import { h, need, rich } from './dom';
import { instant, pause, span } from './replay';

export type SourceKind = 'measured' | 'staged' | 'worked';
export type Line = [key: string, value: string];

const log = need<HTMLElement>('[data-log]');

const sourceWords: Record<SourceKind, string> = {
  measured: 'measured',
  staged: 'staged',
  worked: 'worked out',
};

export function scroll(): void {
  log.scrollTo({ top: log.scrollHeight, behavior: instant() ? 'auto' : 'smooth' });
}

export function add<T extends HTMLElement>(element: T): T {
  log.append(element);
  scroll();
  return element;
}

export function ask(text: string): void {
  add(h('p', { class: 'msg msg--you' }, text));
}

export async function say(text: string): Promise<void> {
  const paragraph = h('p', { class: 'msg msg--agent' });
  let index = 0;
  for (const part of rich(text)) {
    if (typeof part !== 'string') {
      part.style.setProperty('--i', String(index));
      part.classList.add('word');
      paragraph.append(part);
      index += 1;
      continue;
    }
    for (const piece of part.split(/(\s+)/)) {
      if (piece.trim() === '') {
        paragraph.append(piece);
      } else {
        paragraph.append(h('span', { class: 'word', style: `--i: ${index}` }, piece));
        index += 1;
      }
    }
  }
  add(paragraph);
  await pause(Math.min(1500, 260 + index * 26));
}

export function source(kind: SourceKind, text: string): HTMLElement {
  return h(
    'p',
    { class: 'src' },
    h('span', { class: `tag tag--${kind}` }, sourceWords[kind]),
    h('span', {}, ...rich(text)),
  );
}

export interface Field {
  row: HTMLElement;
  set(value: string): void;
}

export function field(key: string, value: string): Field {
  const shown = h('span', { class: 'json__value' }, value);
  const paint = (text: string) => {
    shown.textContent = text;
    shown.dataset['type'] = text.startsWith('"') ? 'string' : text === 'null' ? 'null' : 'number';
  };
  paint(value);
  const row = h(
    'p',
    { class: 'json__row' },
    h('span', { class: 'json__key' }, `"${key}"`),
    h('span', { class: 'json__colon' }, ': '),
    shown,
  );
  return {
    row,
    set(next: string) {
      if (shown.textContent !== next) {
        paint(next);
      }
    },
  };
}

export interface ToolCard {
  element: HTMLElement;
  body: HTMLElement;
  time(text: string): void;
  run(seconds: number, each?: (elapsed: number) => void): Promise<void>;
  lines(entries: Line[], more?: string): void;
  finish(time: string, failed?: boolean): void;
  source(kind: SourceKind, text: string): void;
}

export function tool(command: string, name: string): ToolCard {
  const time = h('span', { class: 'tool__time' }, '0.0 s');
  const body = h('div', { class: 'tool__body json' });
  const foot = h('div', { class: 'tool__foot' });
  const element = add(
    h(
      'article',
      { class: 'tool', 'data-state': 'running' },
      h(
        'header',
        { class: 'tool__head' },
        h('span', { class: 'tool__dot', 'aria-hidden': 'true' }),
        h('code', { class: 'tool__command' }, h('span', { 'aria-hidden': 'true' }, '$ '), command),
        time,
      ),
      body,
      foot,
      h('p', { class: 'tool__name' }, 'as a tool: ', h('code', {}, name)),
    ),
  );
  return {
    element,
    body,
    time(text: string) {
      time.textContent = text;
    },
    async run(seconds: number, each?: (elapsed: number) => void) {
      await span(seconds, (elapsed) => {
        time.textContent = `${elapsed.toFixed(1)} s`;
        each?.(elapsed);
      });
    },
    lines(entries: Line[], more?: string) {
      for (const [key, value] of entries) {
        body.append(field(key, value).row);
      }
      if (more) {
        body.append(h('p', { class: 'json__more' }, more));
      }
      scroll();
    },
    finish(text: string, failed = false) {
      time.textContent = text;
      element.dataset['state'] = failed ? 'failed' : 'done';
    },
    source(kind: SourceKind, text: string) {
      foot.append(source(kind, text));
      scroll();
    },
  };
}

export function event(stamp: string, text: string, kind: SourceKind = 'measured'): HTMLElement {
  return h(
    'p',
    { class: 'event', 'data-kind': kind },
    h('span', { class: 'event__stamp' }, stamp),
    h('span', {}, ...rich(text)),
  );
}

export function clear(): void {
  log.replaceChildren();
}
