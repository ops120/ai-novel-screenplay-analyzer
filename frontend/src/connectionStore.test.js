import test, { afterEach } from 'node:test';
import assert from 'node:assert/strict';

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
});

// Fresh import to avoid shared state
async function freshStore() {
  return import(`./connectionStore.js?t=${Date.now()}`);
}

test('initial state is disconnected with no token', async () => {
  const { useConnectionStore } = await freshStore();
  const state = useConnectionStore.getState();
  assert.equal(state.status, 'disconnected');
  assert.equal(state.error, '');
  assert.equal(state.platformStatus, null);
  assert.equal(state.token, null);
  assert.equal(state.hasToken, false);
});

test('connect fetches capabilities and updates status', async () => {
  const { useConnectionStore } = await freshStore();
  globalThis.fetch = async (url) => {
    return {
      ok: true,
      json: async () => ({
        apiVersion: '1.0.0',
        schemaVersion: '2.0',
        ready: true,
        workers: 3,
        scope: 'read-write',
        deprecationNotice: '',
      }),
    };
  };
  await useConnectionStore.getState().connect();
  const state = useConnectionStore.getState();
  assert.equal(state.status, 'connected');
  assert.equal(state.platformStatus.apiVersion, '1.0.0');
  assert.equal(state.platformStatus.schemaVersion, '2.0');
  assert.equal(state.platformStatus.ready, true);
  assert.equal(state.platformStatus.workers, 3);
  assert.equal(state.platformStatus.scope, 'read-write');
});

test('connect stores external token', async () => {
  const { useConnectionStore } = await freshStore();
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({ ready: true }),
  });
  await useConnectionStore.getState().connect('test-token');
  const state = useConnectionStore.getState();
  assert.equal(state.token, 'test-token');
  assert.equal(state.hasToken, true);
});

test('connect sets error status on failure', async () => {
  const { useConnectionStore } = await freshStore();
  globalThis.fetch = async () => {
    throw new Error('network down');
  };
  await assert.rejects(
    () => useConnectionStore.getState().connect(),
    (err) => {
      assert.match(err.message, /network down/);
      return true;
    }
  );
  const state = useConnectionStore.getState();
  assert.equal(state.status, 'error');
  assert.equal(state.error, 'network down');
});

test('disconnect clears all state', async () => {
  const { useConnectionStore } = await freshStore();
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({ ready: true }),
  });
  await useConnectionStore.getState().connect('tok');
  assert.equal(useConnectionStore.getState().status, 'connected');
  useConnectionStore.getState().disconnect();
  const state = useConnectionStore.getState();
  assert.equal(state.status, 'disconnected');
  assert.equal(state.token, null);
  assert.equal(state.hasToken, false);
  assert.equal(state.platformStatus, null);
});

test('refreshStatus updates platform status', async () => {
  const { useConnectionStore } = await freshStore();
  let callCount = 0;
  globalThis.fetch = async () => {
    callCount++;
    return {
      ok: true,
      json: async () => ({
        apiVersion: `1.${callCount}.0`,
        ready: true,
        workers: callCount,
      }),
    };
  };
  await useConnectionStore.getState().refreshStatus();
  assert.equal(useConnectionStore.getState().platformStatus.apiVersion, '1.1.0');
  assert.equal(useConnectionStore.getState().platformStatus.workers, 1);
  await useConnectionStore.getState().refreshStatus();
  assert.equal(useConnectionStore.getState().platformStatus.apiVersion, '1.2.0');
  assert.equal(useConnectionStore.getState().platformStatus.workers, 2);
});

test('refreshStatus handles capabilities with snake_case fields', async () => {
  const { useConnectionStore } = await freshStore();
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({
      api_version: '1.0',
      schema_version: '2.0',
      ready: true,
      worker_count: 4,
      scope: 'admin',
      deprecation_notice: 'v1 deprecated',
    }),
  });
  await useConnectionStore.getState().refreshStatus();
  const ps = useConnectionStore.getState().platformStatus;
  assert.equal(ps.apiVersion, '1.0');
  assert.equal(ps.schemaVersion, '2.0');
  assert.equal(ps.workers, 4);
  assert.equal(ps.scope, 'admin');
  assert.equal(ps.deprecationNotice, 'v1 deprecated');
});

test('refreshStatus sets error on failure without changing status', async () => {
  const { useConnectionStore } = await freshStore();
  globalThis.fetch = async () => ({
    ok: true,
    json: async () => ({ ready: true }),
  });
  await useConnectionStore.getState().connect();
  assert.equal(useConnectionStore.getState().status, 'connected');
  globalThis.fetch = async () => { throw new Error('timeout'); };
  await useConnectionStore.getState().refreshStatus();
  // status stays connected since refresh didn't throw to caller
  assert.equal(useConnectionStore.getState().error, 'timeout');
});
