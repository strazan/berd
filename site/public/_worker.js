// The stars of the repository, asked for once a minute for all readers together,
// since GitHub answers one address only 60 times an hour. shields.io counts the
// same stars and answers when GitHub refuses. When neither does, the last number
// goes on for a day, and after that the number of the build (src/lib/stars.ts).
const SOURCES = [
  ['https://api.github.com/repos/strazan/berd', 'stargazers_count'],
  ['https://img.shields.io/github/stars/strazan/berd.json', 'value'],
];
const FRESH_MS = 60_000;

async function countStars() {
  for (const [address, field] of SOURCES) {
    try {
      const answer = await fetch(address, {
        headers: { 'User-Agent': 'berd.cloud' },
        signal: AbortSignal.timeout(3000),
      });
      const value = String((await answer.json())[field]);
      if (answer.ok && /^\d+$/.test(value)) {
        return Number(value);
      }
    } catch {
      // No answer in time: ask the next.
    }
  }
  return null;
}

async function answerStars(request, env, context) {
  const key = new Request(new URL('/stars.json', request.url));
  const kept = await caches.default.match(key);
  const last = kept ? await kept.json() : null;
  let stars = last?.stars ?? null;
  if (!last || Date.now() - last.asked > FRESH_MS) {
    stars = (await countStars()) ?? stars;
    if (stars === null) {
      return env.ASSETS.fetch(key);
    }
    // Kept with the time of the asking, also when the number is an old one, so
    // that a source that refuses is not asked again at once.
    context.waitUntil(
      caches.default.put(
        key,
        Response.json(
          { stars, asked: Date.now() },
          { headers: { 'Cache-Control': 'public, max-age=86400' } },
        ),
      ),
    );
  }
  return Response.json({ stars }, { headers: { 'Cache-Control': 'no-store' } });
}

// Apple probes the first two bytes before accepting a link preview video.
// Cloudflare's static asset binding can return the whole file for that probe.
export default {
  async fetch(request, env, context) {
    if (new URL(request.url).pathname === '/stars.json') {
      return answerStars(request, env, context);
    }
    const asset = await env.ASSETS.fetch(request);
    if (asset.status !== 200 || !asset.headers.get('Content-Type')?.startsWith('video/')) {
      return asset;
    }

    const headers = new Headers(asset.headers);
    headers.set('Accept-Ranges', 'bytes');
    // The page marks the film's address with what is in the file.
    if (new URL(request.url).searchParams.has('v')) {
      headers.set('Cache-Control', 'public, max-age=31536000, immutable');
    }
    const range = request.headers.get('Range')?.match(/^bytes=(\d*)-(\d*)$/i);
    const validator = request.headers.get('If-Range');
    if (
      request.method !== 'GET' ||
      !range ||
      !(range[1] || range[2]) ||
      (validator && validator !== headers.get('ETag') && validator !== headers.get('Last-Modified'))
    ) {
      return new Response(asset.body, { headers });
    }

    const data = await asset.arrayBuffer();
    const length = data.byteLength;
    const start = range[1] ? Number(range[1]) : Math.max(0, length - Number(range[2]));
    const end = range[1] && range[2] ? Math.min(Number(range[2]), length - 1) : length - 1;

    if (start > end) {
      return new Response(null, {
        status: 416,
        headers: { 'Content-Range': `bytes */${length}` },
      });
    }

    headers.set('Content-Range', `bytes ${start}-${end}/${length}`);
    headers.set('Content-Length', String(end - start + 1));
    return new Response(new Uint8Array(data, start, end - start + 1), { status: 206, headers });
  },
};
