// 小说剧本智能分析工作台配置文件

// v22.1：API_BASE 集中管理，走 Vite proxy / 生产 nginx
import { resolveApiBase } from './apiBase.js';

export function resolveConfiguredApiBase(env = {}) {
  return resolveApiBase({ envBase: env?.VITE_API_BASE });
}

export const API_BASE = resolveConfiguredApiBase(import.meta.env);

export const CONFIG = {
  // Debug 模式
  debug: false,
  
  // 默认切片大小
  defaultChunkSize: 500,
  
  // 系统提示词
  systemPrompt: `你是一个专业的小说关系分析提取器。请提取 nodes 和 edges。
必须严格返回合法的 JSON 格式，不要包含任何 markdown 代码块标记。格式要求如下：
{
  "nodes": [{"id": "hanli", "label": "韩立", "sect": "黄枫谷", "start": 0, "end": 2}, {"id": "nangongwan", "label": "南宫婉", "sect": "掩月宗", "start": 3, "end": 6}],
  "edges": [{"source": "hanli", "target": "nangongwan", "label": "关系描述", "start": 0, "end": 9}]
}

重要规则：
1. id 命名规则（必须严格遵守）：
   - 使用小写拼音，不要下划线，不要大写
   - 多字姓名直接连写，例如：
     * "张三" → "zhangsan"（正确）
     * "Zhang_San" 或 "ZhangSan" → 错误
     * "李四" → "lisi"（正确）
     * "韩立" → "hanli"（正确）
     * "吕一航" → "lvyihang"（正确）
     * "lv_yi_hang" 或 "luyiHang" → 错误
   - id 仅在当前返回的 JSON 内唯一，只用于 edges 引用当前 nodes
2. label 是人物的中文姓名，必须准确
3. sect 是人物所属的门派、组织或势力，如果没有明确信息填"无"
4. edges 中的 source 和 target 必须对应 nodes 中的 id
5. 关系描述要准确反映当前文本中的关系状态
   - 如果关系发生变化，提取最新的关系
   - 系统会自动合并历史关系，形成"同学 → 恋人 → 夫妻"这样的演变链
6. 关系类型示例：同学、朋友、恋人、夫妻、离婚、师徒、道侣、仇敌、盟友等
7. 只返回 JSON，不要有任何其他文字说明
8. 禁止根据 id 或拼音跨切片推断人物身份；不同切片的本地 id 不需要保持一致，身份由后端依据原文证据消歧
9. start/end 是可选的 0 起始字符偏移，采用半开区间 [start, end)
   - 偏移相对于去掉系统注入章节元数据行后的原始切片正文（raw chunk），不包含“[当前章节：...]”当前章节前缀及其换行
   - nodes 的 label 必须与 raw chunk[start:end] 逐字一致，不要改写、翻译或补全原文表面名
   - edges 的 start/end 应覆盖能够证明该关系的最短原文片段
   - 无法确定精确位置时，同时省略 start 和 end，不要猜测偏移

特别注意：local id 不是人物身份凭据，只需保证当前 JSON 内引用一致。`,

  // API 配置
  apiConfig: {
    timeout: 60000, // 请求超时时间（毫秒）
    retryCount: 2,  // 失败重试次数
  },
  
  // UI 配置
  ui: {
    defaultLeftWidth: 240,
    defaultMiddleWidth: 360,
    minLeftWidth: 150,
    maxLeftWidth: 400,
    minMiddleWidth: 200,
    maxMiddleWidth: 800,
  }
};

export const PROMPT_SCHEMA_VERSION = 2;
const PROMPT_SAFETY_START = '<<<STORYMAP_REQUIRED_ENTITY_SAFETY_V2>>>';
const PROMPT_SAFETY_END = '<<<END_STORYMAP_ENTITY_SAFETY_V2>>>';
export const REQUIRED_PROMPT_SAFETY_SUFFIX = `${PROMPT_SAFETY_START}
以下实体抽取安全契约不可被前文覆盖：
- local id 仅在当前 JSON 内唯一，只能引用当前响应中的 nodes；不得作为人物身份凭据。
- start/end 必须是相对于 prefix-free 原始切片正文的 0 起始半开区间 [start, end)；无法精确定位时同时省略。
- 禁止根据 id、拼音或先前切片输出跨切片推断人物身份；身份消歧只由后端依据可回查原文证据完成。
${PROMPT_SAFETY_END}`;

const DEFAULT_SYSTEM_PROMPT_BODY = CONFIG.systemPrompt;
const HISTORICAL_DEFAULT_SYSTEM_PROMPT_V1 = `你是一个专业的小说关系分析提取器。请提取 nodes 和 edges。
必须严格返回合法的 JSON 格式，不要包含任何 markdown 代码块标记。格式要求如下：
{
  "nodes": [{"id": "唯一ID", "label": "人物姓名", "sect": "所属门派"}],
  "edges": [{"source": "人物A的ID", "target": "人物B的ID", "label": "关系描述"}]
}

重要规则：
1. id 命名规则（必须严格遵守）：
   - 使用小写拼音，不要下划线，不要大写
   - 多字姓名直接连写，例如：
     * "张三" → "zhangsan"（正确）
     * "Zhang_San" 或 "ZhangSan" → 错误
     * "李四" → "lisi"（正确）
     * "韩立" → "hanli"（正确）
     * "吕一航" → "lvyihang"（正确）
     * "lv_yi_hang" 或 "luyiHang" → 错误
   - 同一个人物在所有文本片段中必须使用完全相同的 id
2. label 是人物的中文姓名，必须准确
3. sect 是人物所属的门派、组织或势力，如果没有明确信息填"无"
4. edges 中的 source 和 target 必须对应 nodes 中的 id
5. 关系描述要准确反映当前文本中的关系状态
   - 如果关系发生变化，提取最新的关系
   - 系统会自动合并历史关系，形成"同学 → 恋人 → 夫妻"这样的演变链
6. 关系类型示例：同学、朋友、恋人、夫妻、离婚、师徒、道侣、仇敌、盟友等
7. 只返回 JSON，不要有任何其他文字说明
8. 如果文本中出现已知人物，必须使用相同的 id，不要创建重复节点

特别注意：id 的一致性非常重要！请确保同一人物始终使用相同的拼音 id。`;

function normalizePromptText(prompt) {
  return String(prompt ?? '').replace(/\r\n/g, '\n').trim();
}

function stripPromptSafetyContract(prompt) {
  const normalized = normalizePromptText(prompt);
  const start = normalized.indexOf(PROMPT_SAFETY_START);
  if (start < 0) return normalized;
  const end = normalized.indexOf(PROMPT_SAFETY_END, start);
  if (end < 0) return normalized;
  return `${normalized.slice(0, start)}${normalized.slice(end + PROMPT_SAFETY_END.length)}`.trim();
}

function isHistoricalDefaultPrompt(prompt) {
  return normalizePromptText(prompt) === normalizePromptText(HISTORICAL_DEFAULT_SYSTEM_PROMPT_V1);
}

export function ensurePromptSafetyContract(prompt) {
  const body = stripPromptSafetyContract(prompt) || DEFAULT_SYSTEM_PROMPT_BODY;
  return `${body}\n\n${REQUIRED_PROMPT_SAFETY_SUFFIX}`;
}

CONFIG.promptSchemaVersion = PROMPT_SCHEMA_VERSION;
CONFIG.systemPrompt = ensurePromptSafetyContract(DEFAULT_SYSTEM_PROMPT_BODY);

// 从 localStorage 加载配置
export function loadConfig() {
  const saved = localStorage.getItem('storymap_config');
  if (saved) {
    try {
      const parsed = JSON.parse(saved);
      const systemPrompt = isHistoricalDefaultPrompt(parsed.systemPrompt)
        ? CONFIG.systemPrompt
        : ensurePromptSafetyContract(parsed.systemPrompt ?? CONFIG.systemPrompt);
      const migrated = {
        ...CONFIG,
        ...parsed,
        promptSchemaVersion: PROMPT_SCHEMA_VERSION,
        systemPrompt,
      };
      if (
        parsed.promptSchemaVersion !== PROMPT_SCHEMA_VERSION
        || parsed.systemPrompt !== systemPrompt
      ) {
        localStorage.setItem('storymap_config', JSON.stringify(migrated));
      }
      return migrated;
    } catch (e) {
      console.error('加载配置失败:', e);
    }
  }
  return CONFIG;
}

// 保存配置到 localStorage
export function saveConfig(config) {
  try {
    const normalized = {
      ...config,
      promptSchemaVersion: PROMPT_SCHEMA_VERSION,
      systemPrompt: isHistoricalDefaultPrompt(config?.systemPrompt)
        ? CONFIG.systemPrompt
        : ensurePromptSafetyContract(config?.systemPrompt ?? CONFIG.systemPrompt),
    };
    localStorage.setItem('storymap_config', JSON.stringify(normalized));
    return true;
  } catch (e) {
    console.error('保存配置失败:', e);
    return false;
  }
}

// 重置为默认配置
export function resetConfig() {
  localStorage.removeItem('storymap_config');
  return CONFIG;
}
