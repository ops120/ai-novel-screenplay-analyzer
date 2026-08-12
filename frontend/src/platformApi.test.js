import test, { afterEach } from 'node:test';
import assert from 'node:assert/strict';

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
});

// Fresh import to avoid shared state
async function freshPlatformApi() {
  return import(`./platformApi.js?t=${Date.now()}`);
}

test('isV1 defaults to false', async () => {
  const { isV1 } = await freshPlatformApi();
  assert.equal(isV1(), false);
});

test('configure sets v1 flag', async () => {
  const { configure, isV1 } = await freshPlatformApi();
  configure({ v1: true });
  assert.equal(isV1(), true);
  configure({ v1: false });
  assert.equal(isV1(), false);
});

test('buildPath returns endpoint as-is when v1 is disabled', async () => {
  const { configure, buildPath } = await freshPlatformApi();
  configure({ v1: false });
  assert.equal(buildPath('/projects'), '/projects');
  assert.equal(buildPath('/projects/p1/tasks'), '/projects/p1/tasks');
  assert.equal(buildPath('/task-progress'), '/task-progress');
});

test('buildPath prepends /v1 when v1 is enabled', async () => {
  const { configure, buildPath } = await freshPlatformApi();
  configure({ v1: true });
  assert.equal(buildPath('/projects'), '/v1/projects');
  assert.equal(buildPath('/projects/p1/tasks'), '/v1/projects/p1/tasks');
  assert.equal(buildPath('/task-progress'), '/v1/task-progress');
});

test('request calls httpClient with correct path when v1 disabled', async () => {
  const { configure, request } = await freshPlatformApi();
  configure({ v1: false });
  let captured;
  globalThis.fetch = async (url, opts) => {
    captured = { url, opts };
    return { ok: true, json: async () => ({ ok: true }) };
  };
  await request('/projects');
  assert.equal(captured.url, '/api/projects');
});

test('request calls httpClient with /v1 prefix when v1 enabled', async () => {
  const { configure, request } = await freshPlatformApi();
  configure({ v1: true });
  let captured;
  globalThis.fetch = async (url, opts) => {
    captured = { url, opts };
    return { ok: true, json: async () => ({ ok: true }) };
  };
  await request('/projects');
  assert.equal(captured.url, '/api/v1/projects');
  // Reset
  configure({ v1: false });
});

test('request passes through fetch options', async () => {
  const { configure, request } = await freshPlatformApi();
  configure({ v1: false });
  let captured;
  globalThis.fetch = async (url, opts) => {
    captured = { url, opts };
    return { ok: true, json: async () => ({}) };
  };
  await request('/projects', {
    method: 'POST',
    body: JSON.stringify({ name: 'test' }),
  });
  assert.equal(captured.opts.method, 'POST');
});

test('requestText returns text response', async () => {
  const { configure, requestText } = await freshPlatformApi();
  configure({ v1: false });
  globalThis.fetch = async () => ({
    ok: true,
    text: async () => 'raw text',
  });
  const result = await requestText('/raw');
  assert.equal(result, 'raw text');
});

test('request propagates errors from httpClient', async () => {
  const { configure, request } = await freshPlatformApi();
  configure({ v1: false });
  globalThis.fetch = async () => ({
    ok: false,
    status: 500,
    json: async () => ({ detail: { message: 'server error' } }),
  });
  await assert.rejects(request('/fail'), (err) => {
    assert.equal(err.status, 500);
    return true;
  });
});
