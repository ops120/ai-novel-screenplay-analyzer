import test, { afterEach } from 'node:test';
import assert from 'node:assert/strict';

import {
  decideEntityResolution,
  listEntityResolutions,
  scanEntityResolutions,
  undoEntityResolution,
} from './entityResolutionApi.js';
import * as reviewState from './entityResolutionReviewState.js';

const originalFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = originalFetch;
});

function jsonResponse(body, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => JSON.stringify(body),
  };
}

test('list and scan use the finalized encoded entity-resolutions routes', async () => {
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    return jsonResponse({
      items: [{
        id: 'resolution 1',
        evidencePoints: 45,
        reasons: [{ code: 'narrative_continuity', points: 20 }],
        blockers: [{ code: 'raw_graph_edge', overrideable: true }],
      }],
      resolutionSummary: { pending: 1 },
    });
  };

  const listed = await listEntityResolutions('novel/1');
  await scanEntityResolutions('novel/1');

  assert.equal(listed.items[0].evidencePoints, 45);
  assert.equal(listed.items[0].reasons[0].code, 'narrative_continuity');
  assert.equal(listed.items[0].blockers[0].overrideable, true);
  assert.deepEqual(calls, [
    {
      url: '/api/projects/novel%2F1/entity-resolutions?status=pending',
      options: undefined,
    },
    {
      url: '/api/projects/novel%2F1/entity-resolutions/scan',
      options: { method: 'POST' },
    },
  ]);
});

test('accept supports map-only, registered aliases, and audited blocker overrides', async () => {
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    return jsonResponse({ status: 'success', resolution: { id: 'r/1', version: 8 } });
  };

  await decideEntityResolution('p/1', 'r/1', {
    action: 'accept',
    expected_version: 7,
    canonical_node_id: 'luweiying',
    map_occurrence: true,
    register_alias: false,
    alias_kind: null,
    override_blockers: false,
    reason: '只映射本次描述',
  });
  await decideEntityResolution('p/1', 'r/1', {
    action: 'accept',
    expected_version: 7,
    canonical_node_id: 'luweiying',
    map_occurrence: true,
    register_alias: true,
    alias_kind: 'dao_name',
    override_blockers: true,
    reason: '人工核对原文后确认道号',
  });

  assert.equal(calls[0].url, '/api/projects/p%2F1/entity-resolutions/r%2F1');
  assert.equal(calls[0].options.method, 'PATCH');
  assert.deepEqual(JSON.parse(calls[0].options.body), {
    action: 'accept',
    expected_version: 7,
    canonical_node_id: 'luweiying',
    map_occurrence: true,
    register_alias: false,
    alias_kind: null,
    override_blockers: false,
    reason: '只映射本次描述',
  });
  assert.deepEqual(JSON.parse(calls[1].options.body), {
    action: 'accept',
    expected_version: 7,
    canonical_node_id: 'luweiying',
    map_occurrence: true,
    register_alias: true,
    alias_kind: 'dao_name',
    override_blockers: true,
    reason: '人工核对原文后确认道号',
  });
});

test('reject and undo always carry the current expected_version', async () => {
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    return jsonResponse({ status: 'success' });
  };

  await decideEntityResolution('p1', 'r1', {
    action: 'reject',
    expected_version: 3,
    reason: '原文明确分别出场',
  });
  await undoEntityResolution('p1', 'r1', {
    expected_version: 4,
    reason: '撤销误操作',
  });

  assert.deepEqual(JSON.parse(calls[0].options.body), {
    action: 'reject',
    expected_version: 3,
    reason: '原文明确分别出场',
  });
  assert.equal(calls[1].url, '/api/projects/p1/entity-resolutions/r1/undo');
  assert.equal(calls[1].options.method, 'POST');
  assert.deepEqual(JSON.parse(calls[1].options.body), {
    expected_version: 4,
    reason: '撤销误操作',
  });
});

test('splitting a provisional same-label group is an explicit versioned decision', async () => {
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    return jsonResponse({ status: 'success', resolution: { id: 'group-1', version: 6 } });
  };

  await decideEntityResolution('p1', 'group-1', {
    action: 'split_provisional',
    expected_version: 5,
    source_node_ids: ['raw-2', 'raw-4'],
    reason: '同名但原文身份不一致',
  });

  assert.equal(calls[0].url, '/api/projects/p1/entity-resolutions/group-1');
  assert.equal(calls[0].options.method, 'PATCH');
  assert.deepEqual(JSON.parse(calls[0].options.body), {
    action: 'split_provisional',
    expected_version: 5,
    source_node_ids: ['raw-2', 'raw-4'],
    reason: '同名但原文身份不一致',
  });
});

test('provisional GET payload stays empty-selected until an explicit raw member is sent in PATCH', async () => {
  assert.equal(typeof reviewState.buildProvisionalSplitPayload, 'function');
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    if (!options) {
      return jsonResponse({
        status: 'success',
        expectedVersion: 5,
        items: [{
          id: 'resolution-provisional-1',
          expectedVersion: 5,
          identityStatus: 'provisional',
          provisionalDisplayGroupId: 'provisional-name-1',
          provisionalRawMembers: [
            { id: 'raw-2', label: '同名人物 · 第二处' },
            { id: 'raw-4', label: '同名人物 · 第四处' },
          ],
        }],
        resolutionSummary: { pending: 1 },
      });
    }
    return jsonResponse({ status: 'success', expectedVersion: 6 });
  };

  const listed = await listEntityResolutions('p1');
  const candidate = listed.items[0];
  assert.equal(candidate.identityStatus, 'provisional');
  assert.equal(candidate.provisionalDisplayGroupId, 'provisional-name-1');
  assert.equal(
    reviewState.buildProvisionalSplitPayload(candidate, [], { expectedVersion: 5 }),
    null,
  );

  const payload = reviewState.buildProvisionalSplitPayload(candidate, ['raw-4'], {
    expectedVersion: 5,
    reason: '第四处不是同一人物',
  });
  await decideEntityResolution('p1', candidate.id, payload);

  assert.deepEqual(JSON.parse(calls[1].options.body), {
    action: 'split_provisional',
    expected_version: 5,
    source_node_ids: ['raw-4'],
    reason: '第四处不是同一人物',
  });
});

test('structured 409 conflicts preserve status, backend code, and map-only recovery', async () => {
  globalThis.fetch = async () => jsonResponse({
    detail: {
      error: 'alias_ownership_conflict',
      message: '该别名已由其他规范人物持有，可改为仅映射本次出现',
      actual_version: 9,
      map_only_allowed: true,
    },
  }, 409);

  await assert.rejects(
    decideEntityResolution('p1', 'r1', {
      action: 'reject',
      expected_version: 8,
    }),
    (error) => {
      assert.equal(error.status, 409);
      assert.equal(error.errorCode, 'alias_ownership_conflict');
      assert.equal(error.body.detail.actual_version, 9);
      assert.equal(error.body.detail.map_only_allowed, true);
      assert.match(error.message, /仅映射本次出现/);
      return true;
    },
  );
});
