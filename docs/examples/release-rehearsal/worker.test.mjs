import assert from 'node:assert/strict';
import { test } from 'node:test';
import { gzipSync } from 'node:zlib';
import worker from './worker.mjs';

const base = 'https://rehearsal.example';
const signedBytes = Buffer.from('example signed content');

test('serves the original versioned APK and setup from compressed assets', async () => {
  for (const filename of ['wiki-agent-0.1.17.apk', 'wiki-agent_0.1.17_x64-setup.exe']) {
    const url = `${base}/rehearsal/${filename}`;
    const env = { ASSETS: { fetch: async (request) => {
      assert.equal(request.url, `${url}.gz`);
      return new Response(request.method === 'HEAD' ? null : gzipSync(signedBytes));
    } } };
    const response = await worker.fetch(new Request(url), env);
    assert.deepEqual(Buffer.from(await response.arrayBuffer()), signedBytes);
    assert.equal(response.headers.get('content-disposition'), `attachment; filename="${filename}"`);
    assert.equal((await worker.fetch(new Request(url, { method: 'HEAD' }), env)).body, null);
  }
});

test('preserves legacy paths and reports missing rehearsal downloads', async () => {
  const legacy = new Request(`${base}/updates/latest.json`);
  const missing = new Request(`${base}/rehearsal/wiki-agent-0.1.19.apk`);
  const env = { ASSETS: { fetch: async (request) => request === legacy ? Response.json({ version: '0.1.7' })
    : new Response(null, { status: 404 }) } };
  assert.deepEqual(await (await worker.fetch(legacy, env)).json(), { version: '0.1.7' });
  assert.equal((await worker.fetch(missing, env)).status, 404);
});
