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

test('filterChapters: 数字只精确匹配对应章号', () => {
  const list = [
    { chapter: '第八章' },
    { chapter: '第八十章' },
    { chapter: '第一百八十章' },
    { chapter: '第一章' },
  ];
  const out = filterChapters(list, '80');
  assert.deepEqual(out.map((item) => item.range.chapter), ['第八十章']);
  assert.equal(out[0].score, 1000);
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
  assert.deepEqual(out.map((item) => item.range.chapter), ['第十七章 厉师兄（1）']);
});

test('filterChapters: 单个数字也只匹配对应章号', () => {
  const list = [
    { chapter: '第二十章' },
    { chapter: '第二章' },
    { chapter: '第一百零二章' },
    { chapter: '第十二章' },
  ];
  const out = filterChapters(list, '2');
  assert.deepEqual(out.map((item) => item.range.chapter), ['第二章']);
});

test('filterChapters(v28 修复)：CJK 子串匹配覆盖百/千位同前缀', () => {
  const list = [
    { chapter: '第七百零二章 炼婴' },
    { chapter: '第一千七百零二章 金剑' },
    { chapter: '第七百二十章 殿议' },
    { chapter: '第一千七百二十章 塌陷' },
    { chapter: '第七百章 先手' },
    { chapter: '第一千七百章 紫电' },
  ];

  // '七百二' → 702 精确 + 720/1702/1720 子串，按章号升序
  assert.deepEqual(
    filterChapters(list, '七百二').map((item) => item.range.chapter),
    [
      '第七百零二章 炼婴',
      '第七百二十章 殿议',
      '第一千七百二十章 塌陷',
    ],
  );

  // 注：'第一千七百零二章'（1702）字面是 '七百零二'，不含连续 '七百二'，不匹配。
  // '七百二十' → 720 精确 + 1720 子串
  assert.deepEqual(
    filterChapters(list, '七百二十').map((item) => item.range.chapter),
    ['第七百二十章 殿议', '第一千七百二十章 塌陷'],
  );

  // '七百' → 700 精确 + 其余 5 个全部含 '七百' 子串
  assert.deepEqual(
    filterChapters(list, '七百').map((item) => item.range.chapter),
    [
      '第七百章 先手',
      '第七百零二章 炼婴',
      '第七百二十章 殿议',
      '第一千七百章 紫电',
      '第一千七百零二章 金剑',
      '第一千七百二十章 塌陷',
    ],
  );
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


test('filterChapters(v28 全面修复)：CJK 多字符输入同时跑精确+子串', () => {
  const list = [
    { chapter: '第七章 修炼难' },
    { chapter: '第十七章 厉师兄（1）' },
    { chapter: '第二十七章 配灵药' },
    { chapter: '第七十章 挑拨' },
    { chapter: '第七十一章 清灵散' },
    { chapter: '第七十七章 对策' },
    { chapter: '第一百七十章 战利品' },
    { chapter: '第七百章 先手' },
    { chapter: '第七百零二章 炼婴' },
    { chapter: '第七百二十章 殿议' },
    { chapter: '第一千七百章 紫电' },
    { chapter: '第一千七百零二章 金剑' },
    { chapter: '第一千七百二十章 塌陷' },
    { chapter: '第一章 山边小村' },
    { chapter: '第十章 入门' },
    { chapter: '第八十章 遇敌' },
  ];
  // '七'：含七的所有章节
  let out = filterChapters(list, '七');
  const chapters = out.map(i => i.range.chapter);
  assert.ok(chapters.includes('第七章 修炼难'));
  assert.ok(chapters.includes('第十七章 厉师兄（1）'));
  assert.ok(chapters.includes('第七十章 挑拨'));
  assert.ok(chapters.includes('第七十七章 对策'));
  assert.ok(chapters.includes('第一百七十章 战利品'));
  assert.ok(chapters.includes('第七百章 先手'));
  assert.ok(chapters.includes('第七百零二章 炼婴'));
  assert.ok(chapters.includes('第一千七百章 紫电'));
  assert.ok(chapters.includes('第一千七百二十章 塌陷'));
  assert.ok(!chapters.includes('第一章 山边小村'));
  assert.ok(!chapters.includes('第十章 入门'));
  assert.ok(!chapters.includes('第八十章 遇敌'));
  // 第七章精确排前
  assert.equal(out[0].range.chapter, '第七章 修炼难');
  assert.equal(out[0].score, 1000);

  // '七百'：所有含'七百'的章节
  out = filterChapters(list, '七百');
  const s7 = out.map(i => i.range.chapter);
  assert.ok(s7.includes('第七百章 先手'));
  assert.ok(s7.includes('第七百零二章 炼婴'));
  assert.ok(s7.includes('第七百二十章 殿议'));
  assert.ok(s7.includes('第一千七百章 紫电'));
  assert.ok(s7.includes('第一千七百零二章 金剑'));
  assert.ok(s7.includes('第一千七百二十章 塌陷'));
  assert.ok(!s7.includes('第七章 修炼难'));
  assert.ok(!s7.includes('第八十章 遇敌'));
  // 第七百章精确排前
  assert.equal(out[0].range.chapter, '第七百章 先手');

  // '七百二'：所有含'七百二'的章节（702、720、1702、1720）
  out = filterChapters(list, '七百二');
  const s72 = out.map(i => i.range.chapter);
  assert.ok(s72.includes('第七百零二章 炼婴'));
  assert.ok(s72.includes('第七百二十章 殿议'));
  assert.ok(s72.includes('第一千七百二十章 塌陷'));
  assert.ok(!s72.includes('第七百章 先手'));
  assert.ok(!s72.includes('第一千七百零二章 金剑'), '1702 字面是「七百零二」不连续' + '不匹配「七百二」');
  assert.ok(!s72.includes('第一千七百章 紫电'));
  assert.equal(out[0].range.chapter, '第七百零二章 炼婴');

  // '70'（阿拉伯）：中文标题不含 '70'，仅 70 命中
  out = filterChapters(list, '70');
  const s70 = out.map(i => i.range.chapter);
  assert.deepEqual(s70, ['第七十章 挑拨']);

  // '第八十章'：完整章名，只有它本身命中
  out = filterChapters(list, '第八十章');
  assert.deepEqual(out.map(i => i.range.chapter), ['第八十章 遇敌']);
});