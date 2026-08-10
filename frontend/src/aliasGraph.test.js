import test from 'node:test';
import assert from 'node:assert/strict';

const { buildAliasLinks, isAliasNode, filterLabelsByQuery, filterAliasesByQuery } = await import('./aliasGraph.js');

test('buildAliasLinks emits dashed link for alias node', () => {
  const nodes = [
    { id: 'laomo', label: '韩老魔', alias_of: 'hanli' },
    { id: 'hanli', label: '韩立' },
  ];
  assert.deepEqual(buildAliasLinks(nodes, []), [{ source: 'laomo', target: 'hanli' }]);
});

test('buildAliasLinks skips when explicit edge already exists', () => {
  const nodes = [{ id: 'laomo', label: '韩老魔', alias_of: 'hanli' }];
  const edges = [{ source: 'laomo', target: 'hanli', label: '道侣' }];
  assert.deepEqual(buildAliasLinks(nodes, edges), []);
});

test('buildAliasLinks skips self links and nodes without alias_of', () => {
  const nodes = [
    { id: 'a', label: 'A', alias_of: 'a' },
    { id: 'b', label: 'B' },
  ];
  assert.deepEqual(buildAliasLinks(nodes, []), []);
});

test('isAliasNode detects alias nodes', () => {
  assert.equal(isAliasNode({ id: 'x', alias_of: 'y' }), true);
  assert.equal(isAliasNode({ id: 'x' }), false);
  assert.equal(isAliasNode(null), false);
});

test('filterLabelsByQuery matches substring case-insensitively', () => {
  const labels = ['韩立', '韩老魔', '韩跑跑', '墨彩环', 'Hanli'];
  assert.deepEqual(filterLabelsByQuery(labels, '韩'), ['韩立', '韩老魔', '韩跑跑']);
  assert.deepEqual(filterLabelsByQuery(labels, 'han'), ['Hanli']);
  assert.deepEqual(filterLabelsByQuery(labels, ''), labels);
  assert.deepEqual(filterLabelsByQuery(labels, '不存在'), []);
});

test('filterAliasesByQuery matches alias or main label', () => {
  const rows = [
    { id: 'a1', alias_label: '韩老魔', main_label: '韩立' },
    { id: 'a2', alias_label: '韩跑跑', main_label: '韩老魔' },
    { id: 'a3', alias_label: '墨彩环', main_label: '墨彩环' },
  ];
  assert.deepEqual(filterAliasesByQuery(rows, '韩老魔').map(r => r.id), ['a1', 'a2']);
  assert.deepEqual(filterAliasesByQuery(rows, '韩立').map(r => r.id), ['a1']);
  assert.deepEqual(filterAliasesByQuery(rows, ''), rows);
});