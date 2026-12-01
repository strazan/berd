import { commandParts } from './command';
import { LEAD_SEPARATOR, type Line } from './lines';

const WHOLE_AT_MOST = 24;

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

function whole(text: string): string {
  return commandParts(text)
    .map((part) =>
      part !== '' && part.length <= WHOLE_AT_MOST
        ? `<span class="whole">${escapeHtml(part)}</span>`
        : escapeHtml(part),
    )
    .join(' ');
}

function codeSpans(text: string): string {
  return text
    .split(/(`[^`]+`)/)
    .map((part) =>
      part.startsWith('`') && part.endsWith('`') && part.length > 2
        ? `<code>${mark('`')}${whole(part.slice(1, -1))}${mark('`')}</code>`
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

function body(line: Line): string {
  if (!line.lead) {
    return inline(line.text);
  }
  return `<span class="lead">${inline(line.lead)}</span>${mark(LEAD_SEPARATOR, 'sep')}<span class="said">${inline(line.text)}</span>`;
}

function attributes(line: Line, modifiers: string[]): string {
  const classes = ['row', `row--${line.kind}`, ...modifiers.map((name) => `row--${name}`)];
  const id = line.id ? ` id="${escapeHtml(`brief-${line.id}`)}"` : '';
  return `class="${classes.join(' ')}"${id} data-n="${String(line.n)}" style="--i:${String(line.n % 24)}"`;
}

function row(line: Line): string {
  const modifiers = [line.tone, line.layout].filter((name) => name !== 'plain');
  switch (line.kind) {
    case 'title':
      return `<h1 ${attributes(line, modifiers)}><span class="row__text">${mark(line.mark)}${body(line)}</span></h1>`;
    case 'summary':
      return `<blockquote ${attributes(line, modifiers)}><p class="row__text">${mark(line.mark)}${body(line)}</p></blockquote>`;
    case 'heading':
      return `<h2 ${attributes(line, modifiers)}><span class="row__text">${mark(line.mark)}${body(line)}</span></h2>`;
    case 'text':
      return `<p ${attributes(line, modifiers)}><span class="row__text">${body(line)}</span></p>`;
    case 'bullet':
      return `<li ${attributes(line, modifiers)}><span class="row__text">${mark(line.mark, 'bullet')}${body(line)}</span></li>`;
    case 'step':
      return `<li ${attributes(line, modifiers)}><span class="row__text">${mark(line.mark, 'step')}${body(line)}</span></li>`;
    case 'fence': {
      const lang = line.lang ? `<span class="lang">${escapeHtml(line.lang)}</span>` : '';
      return `<code ${attributes(line, [line.lang ? 'open' : 'close'])}><span class="row__text">${mark(line.mark)}${lang}</span></code>`;
    }
    case 'code':
      return `<code ${attributes(line, modifiers)}><span class="row__text">${whole(line.text)}</span></code>`;
    case 'blank':
      return `<div ${attributes(line, modifiers)} aria-hidden="true"><span class="row__text"></span></div>`;
    default: {
      const unknown: never = line.kind;
      return unknown;
    }
  }
}

function wrapper(kind: Line['kind']): [string, string] {
  switch (kind) {
    case 'bullet':
      return ['<ul class="rows">', '</ul>'];
    case 'step':
      return ['<ol class="rows">', '</ol>'];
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
      const unknown: never = kind;
      return unknown;
    }
  }
}

export function renderSheet(lines: Line[]): string {
  const parts: string[] = [];
  let open = -1;
  let close = '';
  for (const line of lines) {
    if (line.group !== open) {
      parts.push(close);
      const [before, after] = wrapper(line.kind);
      parts.push(before);
      close = after;
      open = line.group;
    }
    parts.push(row(line));
  }
  parts.push(close);
  return parts.filter(Boolean).join('\n');
}
