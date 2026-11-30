import { defineMiddleware } from 'astro:middleware';
import { repeatedIds } from './lib/ids';

export const onRequest = defineMiddleware(async (context, next) => {
  const response = await next();
  if (!response.headers.get('content-type')?.startsWith('text/html')) {
    return response;
  }
  const repeated = repeatedIds(await response.clone().text());
  if (repeated.length > 0) {
    throw new Error(
      `${context.url.pathname} uses these ids more than once: ${repeated.join(', ')}`,
    );
  }
  return response;
});
