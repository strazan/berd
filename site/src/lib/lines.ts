import type { Block, Item, Layout, Tone } from '../brief';

export type LineKind =
  'title' | 'summary' | 'heading' | 'text' | 'bullet' | 'step' | 'fence' | 'code' | 'blank';

export interface Line {
  n: number;
  kind: LineKind;
  mark: string;
  lead: string;
  text: string;
  tone: Tone;
  layout: Layout;
  id: string;
  lang: string;
  group: number;
  section: string;
}

export const LEAD_SEPARATOR = ': ';

type Draft = Pick<Line, 'kind' | 'mark' | 'text'> & Partial<Line>;

function itemLines(kind: 'bullet' | 'step', layout: Layout, items: Item[]): Draft[] {
  return items.map((item, index) => ({
    kind,
    mark: kind === 'bullet' ? '- ' : `${String(index + 1)}. `,
    lead: item.lead ?? '',
    text: item.text,
    layout,
  }));
}

function blockLines(block: Block): Draft[] {
  switch (block.type) {
    case 'title':
      return [{ kind: 'title', mark: '# ', text: block.text }];
    case 'summary':
      return [{ kind: 'summary', mark: '> ', text: block.text }];
    case 'heading':
      return [{ kind: 'heading', mark: '## ', text: block.text, id: block.id }];
    case 'text':
      return [
        {
          kind: 'text',
          mark: '',
          text: block.text,
          tone: block.tone ?? 'plain',
        },
      ];
    case 'bullets':
      return itemLines('bullet', block.layout ?? 'plain', block.items);
    case 'steps':
      return itemLines('step', block.layout ?? 'plain', block.items);
    case 'code':
      return [
        { kind: 'fence', mark: '```', text: '', lang: block.lang },
        ...block.lines.map((text): Draft => ({ kind: 'code', mark: '', text })),
        { kind: 'fence', mark: '```', text: '' },
      ];
    default: {
      const unknown: never = block;
      return unknown;
    }
  }
}

export function toLines(blocks: Block[]): Line[] {
  const drafts: (Draft & { group: number })[] = [];
  blocks.forEach((block, group) => {
    if (group > 0) {
      drafts.push({ kind: 'blank', mark: '', text: '', group: -1 });
    }
    for (const draft of blockLines(block)) {
      drafts.push({ ...draft, group });
    }
  });
  let section = '';
  return drafts.map((draft, index) => {
    if (draft.kind === 'heading') {
      section = draft.id ?? '';
    }
    return {
      lead: '',
      tone: 'plain',
      layout: 'plain',
      id: '',
      lang: '',
      ...draft,
      section,
      n: index + 1,
    };
  });
}

export function rawLine(line: Line): string {
  const lead = line.lead ? `${line.lead}${LEAD_SEPARATOR}` : '';
  return `${line.mark}${line.lang}${lead}${line.text}`;
}

export function toMarkdown(lines: Line[]): string {
  return `${lines.map(rawLine).join('\n')}\n`;
}

export interface Stats {
  lines: number;
  words: number;
  kilobytes: string;
}

export function stats(lines: Line[]): Stats {
  const markdown = toMarkdown(lines);
  return {
    lines: lines.length,
    words: markdown.split(/\s+/).filter(Boolean).length,
    kilobytes: (new TextEncoder().encode(markdown).length / 1000).toFixed(1),
  };
}
