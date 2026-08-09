// v26.3：章节搜索辅助纯函数（供 ChapterRangePicker 使用）
// parseChapterNumber：把「80 / 第80章 / 第八十章 / 八十 / １２３ / 一千零一章」解析成章节号
// filterChapters：按数字优先 + 文本子串 + 去空白模糊匹配排序

const CJK_DIGITS = {
  零: 0, 〇: 0, 一: 1, 壹: 1, 二: 2, 两: 2, 贰: 2, 三: 3, 叁: 3,
  四: 4, 肆: 4, 五: 5, 伍: 5, 六: 6, 陆: 6, 七: 7, 柒: 7,
  八: 8, 捌: 8, 九: 9, 玖: 9,
};

const CJK_UNITS = { 十: 10, 拾: 10, 百: 100, 佰: 100, 千: 1000, 仟: 1000 };

const SKIP_CHARS = new Set(['第', '章', '回', '节', '卷', '集', '篇']);

// 全角数字转半角（０-９ -> 0-9）
function normalizeFullWidthDigits(text) {
  return String(text).replace(/[０-９]/g, (ch) =>
    String.fromCharCode(ch.charCodeAt(0) - 0xfee0)
  );
}

// 解析章节号；无法解析返回 -1，无数字但可继续文本匹配返回 -1（调用方再用文本匹配）
export function parseChapterNumber(term) {
  if (term === null || term === undefined) return -1;
  const trimmed = String(term).trim();
  if (!trimmed) return -1;

  const half = normalizeFullWidthDigits(trimmed);
  const arabic = half.match(/\d+/);
  if (arabic) return parseInt(arabic[0], 10);

  let total = 0;
  let section = 0;
  let digitValue = -1;
  let hasCjkDigit = false;

  for (const ch of half) {
    if (CJK_UNITS[ch]) {
      const base = digitValue >= 0 ? digitValue : 1;
      section = (section + base) * CJK_UNITS[ch];
      total += section;
      section = 0;
      digitValue = -1;
      hasCjkDigit = true;
    } else if (ch in CJK_DIGITS) {
      digitValue = CJK_DIGITS[ch];
      hasCjkDigit = true;
    } else if (!SKIP_CHARS.has(ch)) {
      // 数字部分已经解析完（后面是章节名），结束解析
      if (hasCjkDigit || digitValue >= 0) break;
      return -1;
    }
  }

  if (!hasCjkDigit) return -1;
  return total + section + (digitValue >= 0 ? digitValue : 0);
}

// 过滤章节列表，返回 [{ range, originalIndex, score }]，已按分数降序
export function filterChapters(list, term) {
  const trimmed = String(term || '').trim();
  if (!trimmed) {
    return list.map((range, originalIndex) => ({ range, originalIndex, score: 0 }));
  }

  const lower = trimmed.toLowerCase();
  const wanted = parseChapterNumber(trimmed);
  const cleanTerm = lower.replace(/\s+/g, '');

  return list
    .map((range, originalIndex) => {
      const rawTitle = (range && typeof range === 'object') ? range.chapter : range;
      const title = String(rawTitle || '');

      const titleNum = parseChapterNumber(title);
      let score = -1;

      if (wanted > 0 && titleNum > 0) {
        if (titleNum === wanted) score = 1000;
        else if (String(titleNum).startsWith(String(wanted))) score = 700;
        else if (String(titleNum).includes(String(wanted))) score = 400;
      }

      if (score < 0 && title.toLowerCase().includes(lower)) score = 200;

      if (score < 0) {
        const cleanTitle = title.replace(/\s+/g, '');
        if (cleanTitle.includes(cleanTerm)) score = 150;
      }

      return { range, originalIndex, score };
    })
    .filter((item) => item.score >= 0)
    .sort((a, b) => b.score - a.score || a.originalIndex - b.originalIndex);
}

// 章节排序键：优先解析「第N章/第N回」开头的编号，
// 避免被标题里的数字（如「厉师兄（1）」）优先命中而错解；
// 无法解析回贡 -1。
const CHAPTER_PREFIX_NUM_RE = /^\s*第\s*([0-9０-９〇零一壹二贰两三叁四肆五伍六陆七柒八捌九玖十拾百佰千仟万]+)\s*[章回节卷]/;

export function chapterSortNumber(title) {
  const text = String(title == null ? '' : title);
  const m = text.match(CHAPTER_PREFIX_NUM_RE);
  if (m) {
    const n = parseChapterNumber(m[1]);
    if (n > 0) return n;
  }
  const n = parseChapterNumber(text);
  return n > 0 ? n : -1;
}

// 章节列表按章节号升序；无法解析章节号的（如「楔子」）排在数字章节之后并保持原相对顺序。
export function sortChapters(chapters = []) {
  return [...chapters].sort((a, b) => {
    const na = chapterSortNumber(a);
    const nb = chapterSortNumber(b);
    if (na < 0 && nb < 0) return 0;
    if (na < 0) return 1;
    if (nb < 0) return -1;
    return na - nb;
  });
}

// 合法但无编号的章节标记（楔子/序/引子/终章等），排序时排在编号章节之后。
const CHAPTER_MARKER_RE = /^(\u6954\u5b50|\u5e8f\u7ae0|\u5e8f\u8a00|\u5e8f|\u5f15\u5b50|\u5c3e\u58f0|\u540e\u8bb0|\u756a\u5916|\u7ec8\u7ae0|\u5927\u7ed3\u5c40|\u7ed3\u5c40|\u524d\u8a00|\u5377\u9996\u8bed)/;

// 判定是否为合法章节标题：编号章节（第X章/第X回/含中文数字前缀）或合法标记章节。
// 用于过滤正文片段等脏值（如“此同 下，——传送法”），避免出现在章节选择器里。
export function isChapterTitle(title) {
  const text = String(title == null ? '' : title).trim();
  if (!text) return false;
  if (chapterSortNumber(text) > 0) return true;
  return CHAPTER_MARKER_RE.test(text);
}

// 过滤章节列表，剔除正文片段等非章节脏值。
export function filterChapterTitles(chapters = []) {
  return chapters.filter((ch) => isChapterTitle(ch));
}

// 供测试使用
// 供测试使用
export const __internals = { CJK_DIGITS, CJK_UNITS, normalizeFullWidthDigits };