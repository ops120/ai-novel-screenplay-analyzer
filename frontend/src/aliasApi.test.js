import test, { afterEach } from 'node:test';
import assert from 'node:assert/strict';

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
});

const { listAliases, createAlias, deleteAlias } = await import('./aliasApi.js');

test('listAliases GET returns aliases array', async () => {
  let seenUrl;
  globalThis.fetch = async (url) => {
    seenUrl = url;
    return {
      ok: true,
      text: async () => JSON.stringify({ aliases: [{ id: 'a1', alias_label: '韩老魔', main_label: '韩立' }] }),
    };
  };
  const aliases = await listAliases('p1');
  assert.equal(seenUrl, '/api/projects/p1/aliases');
  assert.equal(aliases.length, 1);
  assert.equal(aliases[0].alias_label, '韩老魔');
  assert.equal(aliases[0].main_label, '韩立');
});

test('listAliases returns [] on empty payload', async () => {
  globalThis.fetch = async () => ({ ok: true, text: async () => JSON.stringify({ aliases: [] }) });
  assert.deepEqual(await listAliases('p1'), []);
});

test('createAlias POST sends labels and returns body', async () => {
  let seen;
  globalThis.fetch = async (url, options) => {
    seen = { url, options };
    return { ok: true, text: async () => JSON.stringify({ id: 'a2' }) };
  };
  const body = await createAlias('p1', '韩老魔', '韩立');
  assert.equal(seen.url, '/api/projects/p1/aliases');
  assert.equal(seen.options.method, 'POST');
  assert.equal(JSON.parse(seen.options.body).alias_label, '韩老魔');
  assert.equal(JSON.parse(seen.options.body).main_label, '韩立');
  assert.equal(body.id, 'a2');
});

test('deleteAlias DELETE targets alias id', async () => {
  let seen;
  globalThis.fetch = async (url, options) => {
    seen = { url, options };
    return { ok: true, text: async () => JSON.stringify({ status: 'success' }) };
  };
  await deleteAlias('p1', 'a2');
  assert.equal(seen.url, '/api/projects/p1/aliases/a2');
  assert.equal(seen.options.method, 'DELETE');
});

test('api error propagates errorCode and status', async () => {
  globalThis.fetch = async () => ({
    ok: false,
    status: 422,
    text: async () => JSON.stringify({ detail: { error: 'alias_cycle' } }),
  });
  await assert.rejects(createAlias('p1', 'a', 'b'), (err) => {
    assert.equal(err.errorCode, 'alias_cycle');
    assert.equal(err.status, 422);
    return true;
  });
});