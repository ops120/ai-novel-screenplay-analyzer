import assert from 'node:assert/strict';
import test from 'node:test';

import { CONFIG } from './config.js';


test('entity extraction prompt requests optional prefix-free half-open spans', () => {
  const prompt = CONFIG.systemPrompt;

  assert.match(prompt, /"start"\s*:\s*0/);
  assert.match(prompt, /"end"\s*:\s*2/);
  assert.match(prompt, /0\s*起始/);
  assert.match(prompt, /半开区间\s*\[start,\s*end\)/);
  assert.match(prompt, /不包含[^\n]*当前章节[^\n]*前缀/);
  assert.match(prompt, /label[^\n]*raw chunk\[start:end\][^\n]*逐字一致/i);
  assert.match(prompt, /无法确定[^\n]*同时省略[^\n]*start[^\n]*end/);
});

test('entity extraction prompt treats model ids as response-local references only', () => {
  const prompt = CONFIG.systemPrompt;

  assert.match(prompt, /id[^\n]*仅在当前[^\n]*JSON[^\n]*唯一/);
  assert.match(prompt, /禁止[^\n]*跨切片[^\n]*身份/);
  assert.doesNotMatch(prompt, /所有文本片段[^\n]*相同[^\n]*id/i);
  assert.doesNotMatch(prompt, /已知人物[^\n]*相同[^\n]*id/i);

  const exampleEnd = prompt.indexOf('\n}\n\n重要规则');
  assert.ok(exampleEnd > 0, 'prompt should contain a parseable JSON example');
  const example = JSON.parse(prompt.slice(prompt.indexOf('{'), exampleEnd + 2));
  const nodeIds = new Set(example.nodes.map(node => node.id));
  for (const edge of example.edges) {
    assert.equal(nodeIds.has(edge.source), true, `missing source node ${edge.source}`);
    assert.equal(nodeIds.has(edge.target), true, `missing target node ${edge.target}`);
  }
});
