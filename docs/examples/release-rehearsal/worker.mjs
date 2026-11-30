const installer = /^\/rehearsal\/wiki-agent(?:-\d+\.\d+\.\d+\.apk|_\d+\.\d+\.\d+_x64-setup\.exe)$/;

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (!installer.test(url.pathname)) return env.ASSETS.fetch(request);
    if (request.method !== 'GET' && request.method !== 'HEAD') {
      return new Response(null, { status: 405, headers: { Allow: 'GET, HEAD' } });
    }

    const filename = url.pathname.split('/').at(-1);
    url.pathname += '.gz';
    url.search = '';
    const asset = await env.ASSETS.fetch(new Request(url, { method: request.method }));
    if (asset.status !== 200) return asset;

    const body = request.method === 'HEAD' ? null : asset.body.pipeThrough(new DecompressionStream('gzip'));
    return new Response(body, { headers: {
      'Content-Type': filename.endsWith('.apk') ? 'application/vnd.android.package-archive' : 'application/octet-stream',
      'Content-Disposition': `attachment; filename="${filename}"`,
      'Cache-Control': 'no-store',
      'X-Robots-Tag': 'noindex',
    } });
  },
};
