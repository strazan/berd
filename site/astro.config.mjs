import { defineConfig } from 'astro/config';
import { home } from './src/config.ts';

export default defineConfig({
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
