import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseChapterNumber, filterChapters, chapterSortNumber, sortChapters, isChapterTitle, filterChapterTitles, __internals } from './chapterSearch.js';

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
  assert.equal(out.length, 2);
  assert.equal(out[0].originalIndex, 0);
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
test('isChapterTitle: 合法章节标题', () => {
  assert.equal(isChapterTitle('第一章 山边小村'), true);
  assert.equal(isChapterTitle('第一千一百八十八章'), true);
  assert.equal(isChapterTitle('楔子'), true);
  assert.equal(isChapterTitle('序章 前言'), true);
  assert.equal(isChapterTitle('第一回 起源'), true);
});

test('isChapterTitle: 正文片段等脏值', () => {
  assert.equal(isChapterTitle('下面 开始挑战，若是自觉法力亏损严重的，可以先休息一下。等一会再'), false);
  assert.equal(isChapterTitle('此同 下，一些参加庆典之人已经排成十几队的进入广场中的十几座传送法'), false);
  assert.equal(isChapterTitle('书由 ，众多知名学者倾情推荐，北京时代华文书局出版，现已在当当网发'), false);
  assert.equal(isChapterTitle(''), false);
  assert.equal(isChapterTitle(null), false);
  assert.equal(isChapterTitle(undefined), false);
});

test('filterChapterTitles: 剔除脏值保留合法章节', () => {
  const list = [
    '第一章 山边小村',
    '下面 开始挑战，若是自觉法力亏损严重的，可以先休息一下。等一会再',
    '第二十五章 铁精、灵药',
    '书由 ，众多知名学者倾情推荐，北京时代华文书局出版，现已在当当网发',
    '楔子',
  ];
  const out = filterChapterTitles(list);
  assert.deepEqual(out, ['第一章 山边小村', '第二十五章 铁精、灵药', '楔子']);
});

test('sortChapters: 中文数字章节升序且脏值不出现', () => {
  const list = [
    '下面 开始挑战，若是自觉法力亏损严重的，可以先休息一下。等一会再',
    '第二十五章 铁精、灵药',
    '第一章 山边小村',
    '第三章 七玄门',
  ];
  const out = sortChapters(filterChapterTitles(list));
  assert.deepEqual(out, [
    '第一章 山边小村',
    '第三章 七玄门',
    '第二十五章 铁精、灵药',
  ]);
});

test('chapterSortNumber: 优先解析「第N章」开头编号（不被标题中数字干扰）', () => {
  assert.equal(chapterSortNumber('第五章 墨大夫'), 5);
  assert.equal(chapterSortNumber('第十七章 厉师兄（1）'), 17);
  assert.equal(chapterSortNumber('第二百二十五章 铁精、灵药'), 225);
  assert.equal(chapterSortNumber('第一千六百七十六章 暗兽森林'), 1676);
  assert.equal(chapterSortNumber('第80章'), 80);
  assert.equal(chapterSortNumber('楔子'), -1);
  assert.equal(chapterSortNumber(''), -1);
  assert.equal(chapterSortNumber(null), -1);
});

test('sortChapters: 按章节号升序，无法解析的排后', () => {
  const input = [
    '第五章 墨大夫',
    '第三章 七玄门',
    '第一章 山边小村',
    '第十二章 砸瓶子',
    '第十七章 厉师兄（1）',
    '楔子',
  ];
  const out = sortChapters(input);
  assert.deepEqual(out, [
    '第一章 山边小村',
    '第三章 七玄门',
    '第五章 墨大夫',
    '第十二章 砸瓶子',
    '第十七章 厉师兄（1）',
    '楔子',
  ]);
  assert.deepEqual(input, [
    '第五章 墨大夫',
    '第三章 七玄门',
    '第一章 山边小村',
    '第十二章 砸瓶子',
    '第十七章 厉师兄（1）',
    '楔子',
  ]);
});
test('parseChapterNumber: 大写数字 / 〇 / 两 / 拾佰仟', () => {
  assert.equal(parseChapterNumber('第一百零七章'), 107);
  assert.equal(parseChapterNumber('壹佰伍拾'), 150);
  assert.equal(parseChapterNumber('第壹仟贰佰叁拾肆章'), 1234);
  assert.equal(parseChapterNumber('第两章'), 2);
  assert.equal(parseChapterNumber('第〇一章'), 1);
});

test('chapterSortNumber: 前缀容错与大写数字', () => {
  assert.equal(chapterSortNumber('  第十一章 测试'), 11);
  assert.equal(chapterSortNumber('第壹佰伍拾章'), 150);
});
