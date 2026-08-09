import assert from 'node:assert/strict';
import test from 'node:test';

let reviewState = {};
try {
  reviewState = await import('./entityResolutionReviewState.js');
} catch {
  // Keep the first TDD run as an assertion failure when the helper module does
  // not exist yet, instead of aborting test discovery.
}

test('provisional members come only from explicit raw-member response fields', () => {
  assert.equal(typeof reviewState.provisionalRawMembers, 'function');

  assert.deepEqual(reviewState.provisionalRawMembers({
    sourceNode: { id: 'display-left' },
    targetNode: { id: 'canonical-right' },
    nodes: [{ id: 'display-left' }, { id: 'canonical-right' }],
  }), []);

  assert.deepEqual(reviewState.provisionalRawMembers({
    provisionalRawMembers: [
      { id: 'raw-2', label: '同名人物 · 第二处' },
      { id: 'raw-4', label: '同名人物' },
      { id: 'raw-2', label: '重复项' },
    ],
  }), [
    { id: 'raw-2', label: '同名人物 · 第二处' },
    { id: 'raw-4', label: '同名人物' },
  ]);

  assert.deepEqual(reviewState.provisionalRawMembers({
    provisionalRawNodeIds: ['raw-7', 'raw-8'],
  }), [
    { id: 'raw-7', label: 'raw-7' },
    { id: 'raw-8', label: 'raw-8' },
  ]);

  for (const unsupported of [
    { members: [{ id: 'legacy-member' }] },
    { sourceNodeIds: ['legacy-source'] },
    { provisional_raw_members: [{ id: 'snake-member' }] },
    { provisional_raw_node_ids: ['snake-source'] },
    { rawNodeIds: ['raw-node'] },
    { raw_node_ids: ['snake-raw-node'] },
  ]) {
    assert.deepEqual(reviewState.provisionalRawMembers(unsupported), []);
  }
});

test('split source ids contain only explicitly selected known raw members', () => {
  assert.equal(typeof reviewState.selectedProvisionalSourceNodeIds, 'function');
  const members = [
    { id: 'raw-1', label: '第一处' },
    { id: 'raw-2', label: '第二处' },
  ];

  assert.deepEqual(reviewState.selectedProvisionalSourceNodeIds(members, []), []);
  assert.deepEqual(
    reviewState.selectedProvisionalSourceNodeIds(members, ['display-root', 'raw-2', 'raw-2']),
    ['raw-2'],
  );
});

test('formal provisional group response preserves raw members and builds only the selected split', () => {
  assert.equal(typeof reviewState.provisionalRawMembers, 'function');
  assert.equal(typeof reviewState.buildProvisionalSplitPayload, 'function');

  const candidate = {
    id: 'provisional-white-robed-elder',
    itemType: 'provisional_group',
    expectedVersion: 9,
    provisionalRawNodeIds: ['elder-1', 'elder-2'],
    provisionalRawMembers: [
      {
        id: 'elder-1',
        label: 'White-robed elder',
        sect: 'North Sect',
        chapter: 'Chapter 1',
        membershipId: 'membership-1',
        membershipVersion: 1,
        identityStatus: 'provisional',
      },
      {
        id: 'elder-2',
        label: 'White-robed elder',
        sect: 'South Sect',
        chapter: 'Chapter 8',
        membershipId: 'membership-2',
        membershipVersion: 3,
        identityStatus: 'provisional',
      },
    ],
    // Compatibility fields remain in the backend response, but the review
    // state contract is defined by provisionalRawMembers/NodeIds.
    sourceNodeIds: ['display-only-id'],
    members: [{ id: 'display-only-id', label: 'Do not split this id' }],
  };

  assert.deepEqual(
    reviewState.provisionalRawMembers(candidate),
    candidate.provisionalRawMembers,
  );
  assert.equal(
    reviewState.buildProvisionalSplitPayload(candidate, []),
    null,
  );
  assert.deepEqual(
    reviewState.buildProvisionalSplitPayload(candidate, ['elder-2']),
    {
      action: 'split_provisional',
      expected_version: 9,
      source_node_ids: ['elder-2'],
    },
  );
});

test('undo version prefers the project resolution version and never a nested candidate version', () => {
  assert.equal(typeof reviewState.decisionVersion, 'function');

  assert.equal(reviewState.decisionVersion({
    expectedVersion: 12,
    version: 11,
    resolution: { version: 99 },
  }, 4), 12);
  assert.equal(reviewState.decisionVersion({
    expected_version: 13,
    resolution_state: { version: 10 },
    resolution: { version: 98 },
  }, 4), 13);
  assert.equal(reviewState.decisionVersion({
    resolutionState: { version: 14 },
    resolution: { version: 97 },
  }, 4), 14);
  assert.equal(reviewState.decisionVersion({ resolution: { version: 96 } }, 4), 5);
});

test('accept reject split and undo share the same conservative 409 refresh path', async () => {
  assert.equal(typeof reviewState.handleResolutionConflict, 'function');

  for (const operation of ['accept', 'reject', 'split', 'undo']) {
    const events = [];
    let message = '';
    const handled = await reviewState.handleResolutionConflict({
      status: 409,
      body: { detail: { actual_version: 999, error: 'version_conflict' } },
    }, {
      reload: async (...args) => events.push({ type: 'reload', args }),
      setError: value => {
        events.push({ type: 'error' });
        message = value;
      },
    });

    assert.equal(handled, true, operation);
    assert.deepEqual(events, [
      { type: 'reload', args: [] },
      { type: 'error' },
    ], operation);
    assert.match(message, /数据已变化，已刷新/);
    assert.doesNotMatch(message, /999/);
  }
});

test('map-only 409 switches mode, refreshes, then keeps the recovery hint visible', async () => {
  assert.equal(typeof reviewState.handleResolutionConflict, 'function');
  const events = [];
  let message = '';

  const handled = await reviewState.handleResolutionConflict({
    status: 409,
    message: '别名冲突',
    body: {
      detail: {
        map_only_allowed: true,
        message: '该别名已由其他人物持有',
        actual_version: 20,
      },
    },
  }, {
    onMapOnly: () => events.push('map-only'),
    reload: async () => events.push('reload'),
    setError: value => {
      events.push('error');
      message = value;
    },
  });

  assert.equal(handled, true);
  assert.deepEqual(events, ['map-only', 'reload', 'error']);
  assert.match(message, /仍可选择“只映射本次出现”/);
  assert.match(message, /数据已变化，已刷新/);
  assert.doesNotMatch(message, /20/);
});
