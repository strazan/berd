// Apple probes the first two bytes before accepting a link preview video.
// Cloudflare's static asset binding can return the whole file for that probe.
export default {
  async fetch(request, env) {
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
