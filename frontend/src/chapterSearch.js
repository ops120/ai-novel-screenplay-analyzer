// v26.3：章节搜索辅助纯函数（供 ChapterRangePicker 使用）
// parseChapterNumber：把「80 / 第80章 / 第八十章 / 八十 / １２３ / 一千零一章」解析成章节号
// filterChapters：数字章号精确匹配 + 文本子串 + 去空白模糊匹配排序

const CJK_DIGITS = {
  零: 0, 〇: 0, 一: 1, 壹: 1, 二: 2, 两: 2, 贰: 2, 三: 3, 叁: 3,
  四: 4, 肆: 4, 五: 5, 伍: 5, 六: 6, 陆: 6, 七: 7, 柒: 7,
  八: 8, 捌: 8, 九: 9, 玖: 9,
};

const CJK_UNITS = {
  十: 10, 拾: 10,
  百: 100, 佰: 100,
  千: 1000, 仟: 1000,
  万: 10000,
};

const SKIP_CHARS = new Set(['第', '章', '回', '节', '卷', '集', '篇']);
const CHAPTER_PREFIX_NUM_RE = /^\s*第\s*([0-9〇零一壹二贰两三叁四肆五伍六陆七柒八捌九玖十拾百佰千仟万]+)\s*[章回节卷]/;
const CHAPTER_MARKER_RE = /^(?:(?:楔子|序章|序言|引子|尾声|后记|番外|终章|大结局|结局|前言|卷首语)(?:\s+.*)?|序(?:\s+.*)?)$/;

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
  const prefixMatch = half.match(CHAPTER_PREFIX_NUM_RE);
  const numericText = prefixMatch ? prefixMatch[1] : half;
  const arabic = numericText.match(/\d+/);
  if (arabic) return parseInt(arabic[0], 10);

  let total = 0;
  let section = 0;
  let digitValue = -1;
  let hasCjkDigit = false;

  for (const ch of numericText) {
    if (CJK_UNITS[ch]) {
      const unit = CJK_UNITS[ch];
      if (unit === 10000) {
        const sectionValue = section + (digitValue >= 0 ? digitValue : 0);
        total += (sectionValue || 1) * unit;
        section = 0;
      } else {
        const base = digitValue >= 0 ? digitValue : 1;
        section += base * unit;
      }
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

// 只从「第N章/回/节/卷」前缀读取排序号，标题末尾的卷次、注释数字不得覆盖章号。
export function chapterSortNumber(title) {
  const text = normalizeFullWidthDigits(String(title == null ? '' : title));
  const match = text.match(CHAPTER_PREFIX_NUM_RE);
  if (!match) return -1;
  const number = parseChapterNumber(match[1]);
  return number > 0 ? number : -1;
}

// 过滤章节列表，返回 [{ range, originalIndex, score }]；匹配项始终按真实章号升序。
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

      const titleNum = chapterSortNumber(title);
      let score = -1;

      // v28：CJK/数字输入永远同时跑精确章号 + 标题子串。
      // 例：'七百' → 700/702/720/1700/1702/1720 全部展示，精确 1000 分排前。
      // 例：'第十七章' → 只 17；'70'（阿拉伯）→ 中文标题不含 '70'，仅 70 命中。
      if (wanted > 0 && titleNum > 0 && titleNum === wanted) score = 1000;
      if (score < 0 && title.includes(trimmed)) score = 800;
      if (score < 0 && title.toLowerCase().includes(lower)) score = 200;
      if (score < 0) {
        const cleanTitle = title.replace(/\s+/g, '');
        if (cleanTitle.includes(cleanTerm)) score = 150;
      }

      return { range, originalIndex, score, titleNum };
    })
    .filter((item) => item.score >= 0)
    .sort((a, b) => {
      if (a.titleNum > 0 && b.titleNum > 0 && a.titleNum !== b.titleNum) {
        return a.titleNum - b.titleNum;
      }
      if (a.titleNum > 0 && b.titleNum <= 0) return -1;
      if (a.titleNum <= 0 && b.titleNum > 0) return 1;
      return a.originalIndex - b.originalIndex;
    })
    .map(({ titleNum, ...item }) => item);
}

// 合法章节必须具有严格章节前缀，或是完整的特殊章节标记；任意含数字正文不算章节。
export function isChapterTitle(title) {
  const text = String(title == null ? '' : title).trim();
  if (!text) return false;
  return chapterSortNumber(text) > 0 || CHAPTER_MARKER_RE.test(text);
}

export function filterChapterTitles(chapters = []) {
  if (!Array.isArray(chapters)) return [];
  return chapters.filter((chapter) => isChapterTitle(chapter));
}

// 数字章节升序，无法解析的合法标记排在最后并保持输入顺序。
export function sortChapters(chapters = []) {
  if (!Array.isArray(chapters)) return [];
  return chapters
    .map((chapter, originalIndex) => ({
      chapter,
      originalIndex,
      number: chapterSortNumber(chapter),
    }))
    .sort((a, b) => {
      if (a.number > 0 && b.number > 0 && a.number !== b.number) {
        return a.number - b.number;
      }
      if (a.number > 0 && b.number <= 0) return -1;
      if (a.number <= 0 && b.number > 0) return 1;
      return a.originalIndex - b.originalIndex;
    })
    .map((item) => item.chapter);
}

// 章节选择器的唯一入口：严格过滤、按章号保留首次出现，再进行稳定排序。
export function prepareChapterOptions(chapters = []) {
  const seen = new Set();
  const deduped = [];

  for (const chapter of filterChapterTitles(chapters)) {
    const text = String(chapter).trim();
    const number = chapterSortNumber(text);
    const key = number > 0 ? `number:${number}` : `marker:${text}`;
    if (seen.has(key)) continue;
    seen.add(key);
    deduped.push(text);
  }

  return sortChapters(deduped);
}

// 供测试使用
export const __internals = { CJK_DIGITS, CJK_UNITS, normalizeFullWidthDigits };
