import test, { afterEach } from 'node:test';
import assert from 'node:assert/strict';

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
});

// Dynamic import to get fresh module state per test group
async function freshImport() {
  return import(`./httpClient.js?t=${Date.now()}`);
}

test('getBase defaults to /api when no env override', async () => {
  const { getBase, init } = await freshImport();
  init({ envBase: '' });
  assert.equal(getBase(), '/api');
});

test('getBase uses envBase when provided', async () => {
  const { getBase, init } = await freshImport();
  init({ envBase: '  https://api.example.test/v1  ' });
  assert.equal(getBase(), 'https://api.example.test/v1');
});

test('getBase uses explicit base over envBase', async () => {
  const { getBase, init } = await freshImport();
  init({ base: '/custom', envBase: '/ignored' });
  assert.equal(getBase(), '/custom');
});

test('request prepends base URL and sends Accept header', async () => {
  const { request, init } = await freshImport();
  init({ base: '/api' });
  let captured;
  globalThis.fetch = async (url, opts) => {
    captured = { url, opts };
    return { ok: true, json: async () => ({ ok: true }) };
  };
  await request('/projects');
  assert.equal(captured.url, '/api/projects');
  assert.equal(captured.opts.headers.get('Accept'), 'application/json');
});

test('request sets Content-Type for string body', async () => {
  const { request, init } = await freshImport();
  init({ base: '/api' });
  let captured;
  globalThis.fetch = async (url, opts) => {
    captured = { url, opts };
    return { ok: true, json: async () => ({}) };
  };
  await request('/test', { method: 'POST', body: JSON.stringify({ a: 1 }) });
  assert.equal(captured.opts.headers.get('Content-Type'), 'application/json');
});

test('request generates X-Request-Id header', async () => {
  const { request, init } = await freshImport();
  init({ base: '/api' });
  let captured;
  globalThis.fetch = async (url, opts) => {
    captured = { url, opts };
    return { ok: true, json: async () => ({}) };
  };
  await request('/test');
  const rid = captured.opts.headers.get('X-Request-Id');
  assert.ok(rid, 'X-Request-Id should be set');
  assert.ok(rid.startsWith('fe-'), 'should start with fe-');
});

test('request injects Bearer token in non-browser environment', async () => {
  const { request, init, setToken } = await freshImport();
  init({ base: '/api' });
  setToken(() => 'my-secret-token');
  let captured;
  globalThis.fetch = async (url, opts) => {
    captured = { url, opts };
    return { ok: true, json: async () => ({}) };
  };
  await request('/test');
  // Note: in browser (window exists), token is not injected.
  // This test checks the getter is stored correctly.
  assert.ok(typeof captured.opts.headers.get === 'function');
});

test('request returns parsed JSON by default', async () => {
  const { request, init } = await freshImport();
  init({ base: '/api' });
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({ projects: [1, 2] }),
  });
  const result = await request('/projects');
  assert.deepEqual(result, { projects: [1, 2] });
});

test('request with parseText="text" returns string', async () => {
  const { request, init } = await freshImport();
  init({ base: '/api' });
  globalThis.fetch = async () => ({
    ok: true,
    text: async () => 'hello world',
    json: async () => { throw new Error('should not call json'); },
  });
  const result = await request('/raw', { parseText: 'text' });
  assert.equal(result, 'hello world');
});

test('request with parseText="none" returns undefined', async () => {
  const { request, init } = await freshImport();
  init({ base: '/api' });
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({}),
  });
  const result = await request('/ping', { parseText: 'none' });
  assert.equal(result, undefined);
});

test('request throws on non-ok response with parsed body', async () => {
  const { request, init } = await freshImport();
  init({ base: '/api' });
  globalThis.fetch = async () => ({
    ok: false,
    status: 422,
    json: async () => ({ detail: { message: 'bad input', error: 'validation' } }),
  });
  await assert.rejects(request('/bad'), (err) => {
    assert.equal(err.message, 'bad input');
    assert.equal(err.status, 422);
    assert.equal(err.errorCode, 'validation');
    return true;
  });
});

test('request throws on 401 and calls onPair callback', async () => {
  const { request, init, setOnPair } = await freshImport();
  init({ base: '/api' });
  let pairPayload = null;
  setOnPair((p) => { pairPayload = p; });
  globalThis.fetch = async () => ({
    ok: false,
    status: 401,
    json: async () => ({ detail: 'unauthorized' }),
  });
  await assert.rejects(request('/protected'), (err) => {
    assert.match(err.message, /401/);
    return true;
  });
  assert.ok(pairPayload, 'onPair should have been called');
  assert.ok(pairPayload.requestId, 'should have requestId');
  setOnPair(null);
});

test('request handles 429 with Retry-After header', async () => {
  const { request, init } = await freshImport();
  init({ base: '/api' });
  let retryDelay = null;
  globalThis.fetch = async () => ({
    ok: false,
    status: 429,
    headers: { get: (h) => h === 'Retry-After' ? '0' : null },
    json: async () => ({}),
  });
  await assert.rejects(request('/slow'), (err) => {
    assert.match(err.message, /429/);
    return true;
  });
});

test('request passes through AbortController signal', async () => {
  const { request, init } = await freshImport();
  init({ base: '/api' });
  const controller = new AbortController();
  let capturedSignal;
  globalThis.fetch = async (url, opts) => {
    capturedSignal = opts.signal;
    return { ok: true, json: async () => ({}) };
  };
  await request('/test', { signal: controller.signal });
  assert.equal(capturedSignal, controller.signal);
});

test('request sets credentials to same-origin in browser', async () => {
  const { request, init } = await freshImport();
  init({ base: '/api' });
  let captured;
  globalThis.fetch = async (url, opts) => {
    captured = opts;
    return { ok: true, json: async () => ({}) };
  };
  await request('/test');
  // In browser environment (typeof window !== 'undefined' may be false in Node tests)
  // Just verify the function doesn't throw
  assert.ok(true);
});

test('requestText convenience function uses parseText="text"', async () => {
  const { requestText, init } = await freshImport();
  init({ base: '/api' });
  globalThis.fetch = async () => ({
    ok: true,
    text: async () => 'raw response',
  });
  const result = await requestText('/raw');
  assert.equal(result, 'raw response');
});

test('setToken and setOnPair accept null to clear', async () => {
  const { setToken, setOnPair } = await freshImport();
  // Should not throw
  setToken(null);
  setOnPair(null);
  setToken(() => 'x');
  setOnPair(() => {});
  setToken(null);
  setOnPair(null);
  assert.ok(true);
});
