import type { PlateName } from '../brief';
import { LEAD_SEPARATOR, type Line } from './lines';

const ESCAPES: Record<string, string> = {
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
};

export function escapeHtml(text: string): string {
  return text.replace(/[&<>"]/g, (character) => ESCAPES[character] ?? character);
}

function mark(text: string, kind = ''): string {
  const classes = kind ? `md md--${kind}` : 'md';
  return `<span class="${classes}">${escapeHtml(text)}</span>`;
}

function codeSpans(text: string): string {
  return text
    .split(/(`[^`]+`)/)
    .map((part) =>
      part.startsWith('`') && part.endsWith('`') && part.length > 2
        ? `<code>${mark('`')}${escapeHtml(part.slice(1, -1))}${mark('`')}</code>`
        : escapeHtml(part),
    )
    .join('');
}

function linkSpans(text: string): string {
  return text
    .split(/(\[[^\]]+\]\([^)]+\))/)
    .map((part) => {
      const link = /^\[([^\]]+)\]\(([^)]+)\)$/.exec(part);
      const [, label, address] = link ?? [];
      return label && address
        ? `<a href="${escapeHtml(address)}">${mark('[')}${codeSpans(label)}${mark(`](${address})`)}</a>`
        : codeSpans(part);
    })
    .join('');
}

export function inline(text: string): string {
  return text
    .split(/(\*\*.+?\*\*)/)
    .map((part) =>
      part.startsWith('**') && part.endsWith('**') && part.length > 4
        ? `<strong>${mark('**')}${linkSpans(part.slice(2, -2))}${mark('**')}</strong>`
        : linkSpans(part),
    )
    .join('');
}

function note(line: Line): string {
  if (!line.note) {
    return '';
  }
  return `<span class="note"><span class="note__to">Human: </span>${escapeHtml(line.note)}</span>`;
}

function lastWordLeaning(text: string): string {
  const cut = text.lastIndexOf(' ') + 1;
  return `${escapeHtml(text.slice(0, cut))}<em>${escapeHtml(text.slice(cut))}</em>`;
}

function body(line: Line): string {
  if (line.kind === 'heading' || line.tone === 'salute') {
    return lastWordLeaning(line.text);
  }
  if (!line.lead) {
    return inline(line.text);
  }
  return `<span class="lead">${inline(line.lead)}</span>${mark(LEAD_SEPARATOR, 'sep')}<span class="said">${inline(line.text)}</span>`;
}

function attributes(line: Line, modifiers: string[]): string {
  const classes = ['row', `row--${line.kind}`, ...modifiers.map((name) => `row--${name}`)];
  const id = line.id ? ` id="${escapeHtml(line.id)}"` : '';
  return `class="${classes.join(' ')}"${id} data-n="${String(line.n)}" style="--i:${String(line.n % 24)}"`;
}

function row(line: Line): string {
  const modifiers = [line.tone, line.layout].filter((name) => name !== 'plain');
  switch (line.kind) {
    case 'title':
      return `<h1 ${attributes(line, modifiers)}><span class="row__text">${mark(line.mark)}${body(line)}</span></h1>`;
    case 'summary':
      return `<blockquote ${attributes(line, modifiers)}><p class="row__text">${mark(line.mark)}${body(line)}</p>${note(line)}</blockquote>`;
    case 'heading':
      return `<h2 ${attributes(line, modifiers)}><span class="row__text">${mark(line.mark)}${body(line)}</span></h2>`;
    case 'text':
      return `<p ${attributes(line, modifiers)}><span class="row__text">${body(line)}</span>${note(line)}</p>`;
    case 'bullet':
      return `<li ${attributes(line, modifiers)}><span class="row__text">${mark(line.mark, 'bullet')}${body(line)}</span>${note(line)}</li>`;
    case 'step':
      return `<li ${attributes(line, modifiers)}><span class="row__text">${mark(line.mark, 'step')}${body(line)}</span>${note(line)}</li>`;
    case 'fence': {
      const lang = line.lang ? `<span class="lang">${escapeHtml(line.lang)}</span>` : '';
      return `<code ${attributes(line, [line.lang ? 'open' : 'close'])}><span class="row__text">${mark(line.mark)}${lang}</span></code>`;
    }
    case 'code':
      return `<code ${attributes(line, modifiers)}><span class="row__text">${escapeHtml(line.text)}</span></code>`;
    case 'blank':
      return `<div ${attributes(line, modifiers)} aria-hidden="true"><span class="row__text"></span></div>`;
    default: {
      const unknown: never = line.kind;
      return unknown;
    }
  }
}

function wrapper(line: Line): [string, string] {
  const layout = line.layout === 'plain' ? '' : ` rows--${line.layout}`;
  switch (line.kind) {
    case 'bullet':
      return [`<ul class="rows${layout}">`, '</ul>'];
    case 'step':
      return [`<ol class="rows${layout}">`, '</ol>'];
    case 'fence':
    case 'code':
      return ['<pre class="rows rows--code">', '</pre>'];
    case 'title':
    case 'summary':
    case 'heading':
    case 'text':
    case 'blank':
      return ['', ''];
    default: {
      const unknown: never = line.kind;
      return unknown;
    }
  }
}

export type Part = { kind: 'rows'; html: string } | { kind: 'plate'; name: PlateName };

export interface Sheet {
  id: string;
  title: string;
  first: number;
  last: number;
  parts: Part[];
}

function renderParts(lines: Line[]): Part[] {
  const parts: Part[] = [];
  let html: string[] = [];
  let open = -1;
  let close = '';
  const flush = (): void => {
    html.push(close);
    close = '';
    open = -1;
    const joined = html.filter(Boolean).join('\n');
    if (joined) {
      parts.push({ kind: 'rows', html: joined });
    }
    html = [];
  };
  for (const line of lines) {
    if (line.group !== open) {
      html.push(close);
      const [before, after] = wrapper(line);
      html.push(before);
      close = after;
      open = line.group;
    }
    html.push(row(line));
    if (line.plates.length > 0) {
      flush();
      for (const name of line.plates) {
        parts.push({ kind: 'plate', name });
      }
    }
  }
  flush();
  return parts;
}

export function renderSheets(lines: Line[], openingTitle: string): Sheet[] {
  const groups: Line[][] = [];
  for (const line of lines) {
    if (line.kind === 'heading' || groups.length === 0) {
      groups.push([]);
    }
    groups.at(-1)?.push(line);
  }
  return groups.map((group) => {
    const heading = group.find((line) => line.kind === 'heading');
    return {
      id: heading?.id ?? 'opening',
      title: heading?.text ?? openingTitle,
      first: group[0]?.n ?? 0,
      last: group.at(-1)?.n ?? 0,
      parts: renderParts(group),
    };
  });
}
