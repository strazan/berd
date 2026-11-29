import type { APIRoute } from 'astro';
import { brief } from '../brief';
import { toLines, toMarkdown } from '../lib/lines';

export const GET: APIRoute = () =>
  new Response(toMarkdown(toLines(brief)), {
    headers: { 'Content-Type': 'text/plain; charset=utf-8' },
  });
