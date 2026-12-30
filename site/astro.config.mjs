import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { defineConfig } from 'astro/config';
import { home } from './src/config.ts';

// A mark of what is in the home page's film goes into its addresses, so that a
// browser can keep the film for good (public/_worker.js) and still gets a new one.
const film = createHash('sha256');
for (const end of [
  '-wide.webm',
  '-wide.mp4',
  '-wide-1600.webm',
  '-wide-1600.mp4',
  '-wide.webp',
  '-tall.webm',
  '-tall.mp4',
  '-tall.webp',
]) {
  film.update(readFileSync(new URL(`./public/new/berdcloud${end}`, import.meta.url)));
}

export default defineConfig({
  vite: {
    define: {
      'import.meta.env.FILM_VERSION': JSON.stringify(film.digest('hex').slice(0, 10)),
    },
  },
  site: home.url,
  output: 'static',
  compressHTML: true,
  build: {
    inlineStylesheets: 'always',
  },
  devToolbar: {
    enabled: false,
  },
  server: {
    host: '127.0.0.1',
    port: 4321,
  },
});
