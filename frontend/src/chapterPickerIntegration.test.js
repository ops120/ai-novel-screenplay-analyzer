import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const appSource = readFileSync(new URL('./App.jsx', import.meta.url), 'utf8');

test('章节选择器统一使用严格过滤、去重和章号排序结果', () => {
  assert.match(
    appSource,
    /import \{ filterChapters, prepareChapterOptions \} from '\.\/chapterSearch\.js';/
  );
  assert.match(
    appSource,
    /const source = chapterOptions\.length > 0 \? chapterOptions : fromEdges;/
  );
  assert.match(appSource, /return prepareChapterOptions\(source\);/);
});
