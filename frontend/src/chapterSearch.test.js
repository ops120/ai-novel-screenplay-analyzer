import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseChapterNumber, filterChapters, __internals } from './chapterSearch.js';
import * as chapterSearch from './chapterSearch.js';

test('parseChapterNumber: 阿拉伯数字', () => {
  assert.equal(parseChapterNumber('80'), 80);
  assert.equal(parseChapterNumber('第80章'), 80);
  assert.equal(parseChapterNumber('123'), 123);
});

test('parseChapterNumber: 中文数字', () => {
  assert.equal(parseChapterNumber('第八十章'), 80);
  assert.equal(parseChapterNumber('八十'), 80);
  assert.equal(parseChapterNumber('第十章'), 10);
  assert.equal(parseChapterNumber('十'), 10);
  assert.equal(parseChapterNumber('第一百零五章'), 105);
  assert.equal(parseChapterNumber('一千零一章'), 1001);
  assert.equal(parseChapterNumber('零'), 0);
});

test('parseChapterNumber: 全角数字归一化', () => {
  assert.equal(parseChapterNumber('１２３'), 123);
  assert.equal(parseChapterNumber('第１２章'), 12);
});

test('parseChapterNumber: 无法解析', () => {
  assert.equal(parseChapterNumber('韩立'), -1);
  assert.equal(parseChapterNumber(''), -1);
  assert.equal(parseChapterNumber(null), -1);
  assert.equal(parseChapterNumber(undefined), -1);
});

test('parseChapterNumber: 数字优先于文本', () => {
  assert.equal(parseChapterNumber('第3卷'), 3);
});

test('filterChapters: 空 term 返回全部原始顺序', () => {
  const list = [{ chapter: '第十章' }, { chapter: '第十一章' }];
  const out = filterChapters(list, '');
  assert.equal(out.length, 2);
  assert.equal(out[0].originalIndex, 0);
});

test('filterChapters: 数字精确匹配优先', () => {
  const list = [
    { chapter: '第十章 入门' },
    { chapter: '第八十章 遇敌' },
    { chapter: '第十二章 试炼' },
    { chapter: '第八章 起步' },
  ];
  const out = filterChapters(list, '第八十章');
  assert.equal(out[0].originalIndex, 1);
  assert.equal(out[0].score, 1000);
});

test('filterChapters: 数字前缀/包含匹配', () => {
  const list = [
    { chapter: '第八章' },
    { chapter: '第八十章' },
    { chapter: '第一百八十章' },
    { chapter: '第一章' },
  ];
  const out = filterChapters(list, '80');
  assert.equal(out[0].range.chapter, '第八十章');
  assert.ok(out.some(x => x.range.chapter === '第一百八十章'));
});

test('filterChapters: 文本子串匹配', () => {
  const list = [
    { chapter: '第八十章 遇敌' },
    { chapter: '第十章 入门' },
    { chapter: '第二十章 重逢遇敌' },
  ];
  const out = filterChapters(list, '遇敌');
  assert.deepEqual(out.map((item) => item.range.chapter), [
    '第二十章 重逢遇敌',
    '第八十章 遇敌',
  ]);
});

test('filterChapters: 去空白模糊匹配', () => {
  const list = [{ chapter: '第八十 章 遇敌' }, { chapter: '第一章 出发' }];
  const out = filterChapters(list, '八十章遇敌');
  assert.equal(out.length, 1);
  assert.equal(out[0].originalIndex, 0);
});

test('filterChapters: 无匹配返回空', () => {
  const list = [{ chapter: '第一章' }];
  assert.equal(filterChapters(list, '不存在').length, 0);
});

test('normalizeFullWidthDigits: 全角转半角', () => {
  assert.equal(__internals.normalizeFullWidthDigits('１２３'), '123');
  assert.equal(__internals.normalizeFullWidthDigits('abc'), 'abc');
});

test('filterChapters: 章节标题末尾数字不覆盖真正章号', () => {
  const list = [
    { chapter: '第一章 山边小村' },
    { chapter: '第十七章 厉师兄（1）' },
    { chapter: '第一百七十章 重逢' },
  ];
  const out = filterChapters(list, '17');
  assert.deepEqual(out.map((item) => item.range.chapter), [
    '第十七章 厉师兄（1）',
    '第一百七十章 重逢',
  ]);
});

test('filterChapters: 数字搜索结果始终按章号升序', () => {
  const list = [
    { chapter: '第二十章' },
    { chapter: '第二章' },
    { chapter: '第一百零二章' },
    { chapter: '第十二章' },
  ];
  const out = filterChapters(list, '2');
  assert.deepEqual(out.map((item) => item.range.chapter), [
    '第二章',
    '第十二章',
    '第二十章',
    '第一百零二章',
  ]);
});

test('parseChapterNumber: 支持万位中文章号并优先章节前缀', () => {
  assert.equal(parseChapterNumber('第一万零一章'), 10001);
  assert.equal(parseChapterNumber('第十七章 厉师兄（1）'), 17);
});

test('isChapterTitle: 含数字正文和序列正文不是章节标题', () => {
  assert.equal(chapterSearch.isChapterTitle?.('2024年市场情况说明'), false);
  assert.equal(chapterSearch.isChapterTitle?.('本段共123字'), false);
  assert.equal(chapterSearch.isChapterTitle?.('序列处理结果'), false);
  assert.equal(chapterSearch.isChapterTitle?.('第一万零一章 新纪元'), true);
});

test('prepareChapterOptions: 过滤、按章号去重并升序排列', () => {
  const input = [
    '第二十章 后记（2）',
    '2024年市场情况说明',
    '第二章 开端',
    '第二十章 延迟更新说明',
    '第一万零一章 新纪元',
    '楔子',
    '第十二章 转折',
  ];
  assert.deepEqual(chapterSearch.prepareChapterOptions?.(input), [
    '第二章 开端',
    '第十二章 转折',
    '第二十章 后记（2）',
    '第一万零一章 新纪元',
    '楔子',
  ]);
});
