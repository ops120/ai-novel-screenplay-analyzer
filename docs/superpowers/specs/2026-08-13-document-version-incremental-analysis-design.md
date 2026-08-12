# 原文版本与增量分析设计

- 日期：2026-08-13
- 状态：待评审
- 适用系统：AI 长篇内容智能研判系统
- 目标版本：分阶段交付

## 1. 背景与问题

当前系统以项目为单位保存一份原文，并将全文按固定字数切片交给大模型抽取人物和关系。重新上传大文件时，`project_text` 中的原文会被覆盖；重新运行分析时，任务从新版原文第一个切片开始，但已有 `nodes` 和 `edges` 不会清空，新结果继续合并到旧图谱。

现有行为会导致以下问题：

1. 相同章节被再次分析后，关系 `occurrence` 重复累计。
2. 修改或删除章节后，旧人物和旧关系无法撤销。
3. 关系描述不断追加到同一条聚合边，不能定位每次变化所属章节。
4. 旧断点只记录切片位置，不绑定原文版本；原文覆盖后继续旧任务可能产生错位。
5. 小文件只保存在前端状态，而任务接口忽略前端提交的 `text` 字段，可能继续分析数据库中的旧原文。

以当前《凡人》项目为例，数据库原文约 796 万字，人物和关系数据规模已达到数千节点、数千边。继续采用“覆盖原文后追加聚合结果”的方式，会持续放大数据污染、模型成本和复核难度。

## 2. 设计目标

本设计需要实现：

- 相同文件不重复分析。
- 末尾新增章节只分析新增内容。
- 中间章节修改时安全替换该章分析结果。
- 章节删除时撤销该章产生的分析结果。
- 完全重建不破坏仍可使用的旧图谱。
- 任务始终绑定创建时的原文版本，不受后续上传影响。
- 小文件和大文件使用同一套后端原文管理流程。
- 保留现有完整图谱、人物档案、关系演化、别名合并和长任务能力。

## 3. 非目标

首期不包含：

- 基于大模型的章节相似度匹配。
- 任意两个历史版本的全文可视化逐字对比。
- 多分支原文协同编辑。
- 自动恢复到任意历史分析版本。
- 从现有聚合边反推逐章关系事件。

旧聚合数据缺少逐章来源，无法可靠拆分。旧项目首次启用真正的章节增量前，必须执行一次基线重建。

## 4. 产品方案

### 4.1 文件上传不再立即覆盖正式版本

用户向已有项目上传新版文件后，系统创建候选原文版本并生成差异报告，不立即替换当前正式版本。

差异报告至少显示：

- 旧版和新版字数、章节数。
- 未变化章节数。
- 新增章节数。
- 修改章节数。
- 删除章节数。
- 重命名或移动章节数。
- 无法可靠匹配、需要人工确认的章节数。

用户可选择：

1. **智能增量（推荐）**：跳过未变化章节，分析新增章节，重算修改章节，撤销删除章节的结果。
2. **完全重建**：基于候选版本重新生成完整分析，成功后整体切换。
3. **仅保存候选版本**：暂不更新正式原文和图谱。
4. **取消**：删除候选版本。

### 4.2 更新模式

#### 完全重建

适用于全书校订、章节结构大幅变化、提示词升级、模型切换或旧数据质量较差的项目。

系统在独立分析运行中生成新结果，旧图谱在此期间继续可用。所有必需任务成功并通过校验后，系统在事务中切换正式原文版本和正式分析运行；失败时保留旧正式版本。

#### 追加分析

适用于只在文件末尾增加章节、旧章节没有任何修改的连载更新。

系统自动确认旧章节全部未变且新增内容连续位于末尾，只分析新增章节。只要发现中间修改、删除或歧义章节，就禁止使用纯追加模式，改为智能增量或完全重建。

#### 智能增量

适用于少量章节新增、修改、删除、重命名或移动。

- 未变化：复用现有分析事件。
- 新增：生成新分析事件。
- 修改：暂存新分析事件，成功后替换旧章事件。
- 删除：在新正式运行中排除旧章事件。
- 重命名：正文不变时复用分析事件并更新章节元数据。
- 移动：正文不变时复用分析事件并更新顺序。
- 歧义：必须由用户确认匹配关系或选择完全重建。

#### 指定章节重算

用户可选择一个或多个章节重新分析，用于修复抽取质量或验证新模型。新结果成功前不移除旧结果。

## 5. 用户流程

```text
上传文件
  → 后端解码并计算全文哈希
  → 创建候选原文版本
  → 识别章节并计算章节哈希
  → 与当前正式版本比较
  → 展示差异报告与推荐模式
  → 用户确认更新模式
  → 创建绑定候选版本的分析运行
  → 分析目标章节并写入暂存事件
  → 校验结果并重聚合受影响关系
  → 原子切换正式版本和正式分析运行
```

项目顶部需要显示：

```text
原文版本：V4
分析版本：V3
状态：原文候选版本尚未同步
```

正常状态显示“已同步”；运行中显示新旧版本、完成章节数和失败章节数，并注明旧图谱仍在使用。

## 6. 数据模型

### 6.1 原文版本

```sql
CREATE TABLE document_versions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    version_number INTEGER NOT NULL,
    file_name TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL,
    chars INTEGER NOT NULL DEFAULT 0,
    chapter_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (
        status IN ('candidate', 'analyzing', 'active', 'archived', 'failed')
    ),
    created_at INTEGER NOT NULL,
    activated_at INTEGER,
    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
    UNIQUE (project_id, version_number)
);
```

全文与元数据分表：

```sql
CREATE TABLE document_contents (
    version_id TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    encoding TEXT NOT NULL DEFAULT 'utf-8',
    FOREIGN KEY (version_id) REFERENCES document_versions(id) ON DELETE CASCADE
);
```

### 6.2 章节版本

```sql
CREATE TABLE document_chapters (
    id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL,
    chapter_key TEXT NOT NULL,
    chapter_index INTEGER NOT NULL,
    title TEXT NOT NULL,
    normalized_title TEXT NOT NULL,
    start_offset INTEGER NOT NULL,
    end_offset INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    FOREIGN KEY (version_id) REFERENCES document_versions(id) ON DELETE CASCADE,
    UNIQUE (version_id, chapter_index)
);
```

`chapter_key` 表示跨版本稳定身份。明确章号优先归一为 `chapter:<number>`；无法得到明确章号时，根据规范标题和相邻章节生成候选键，最终匹配结果存入差异记录。

### 6.3 分析运行

```sql
CREATE TABLE analysis_runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    document_version_id TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (
        mode IN ('full_rebuild', 'append', 'incremental', 'chapter_reanalysis')
    ),
    status TEXT NOT NULL CHECK (
        status IN ('queued', 'running', 'paused', 'failed', 'completed', 'activated', 'cancelled')
    ),
    model_id TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    analysis_config_hash TEXT NOT NULL,
    chunk_size INTEGER NOT NULL,
    concurrency INTEGER NOT NULL,
    total_units INTEGER NOT NULL DEFAULT 0,
    completed_units INTEGER NOT NULL DEFAULT 0,
    failed_units INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    finished_at INTEGER,
    FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE,
    FOREIGN KEY (document_version_id) REFERENCES document_versions(id) ON DELETE CASCADE
);
```

现有 `tasks` 表增加：

- `analysis_run_id`
- `document_version_id`
- `chapter_id`

任务执行、续跑、自动重试和人工失败重试均从绑定的 `document_version_id` 读取原文，禁止重新读取项目的“当前原文”。

### 6.4 人物提及与关系事件

人物提及：

```sql
CREATE TABLE character_mentions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    document_version_id TEXT NOT NULL,
    chapter_id TEXT NOT NULL,
    analysis_run_id TEXT NOT NULL,
    character_id TEXT NOT NULL,
    displayed_name TEXT NOT NULL,
    sect TEXT NOT NULL DEFAULT '',
    evidence_text TEXT NOT NULL DEFAULT '',
    evidence_start INTEGER,
    evidence_end INTEGER,
    confidence REAL,
    status TEXT NOT NULL CHECK (status IN ('staging', 'active', 'superseded')),
    created_at INTEGER NOT NULL
);
```

关系事件：

```sql
CREATE TABLE relationship_events (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    document_version_id TEXT NOT NULL,
    chapter_id TEXT NOT NULL,
    analysis_run_id TEXT NOT NULL,
    source_character_id TEXT NOT NULL,
    target_character_id TEXT NOT NULL,
    relationship_type TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL DEFAULT 'undirected',
    evidence_text TEXT NOT NULL DEFAULT '',
    evidence_start INTEGER,
    evidence_end INTEGER,
    confidence REAL,
    event_order INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (status IN ('staging', 'active', 'superseded')),
    created_at INTEGER NOT NULL
);
```

现有 `nodes` 和 `edges` 暂时保留为展示缓存，不再作为最终事实源：

```text
character_mentions + relationship_events
                  ↓ 聚合
              nodes + edges
                  ↓
完整图谱 / 人物档案 / 关系演化
```

聚合边至少包含出现次数、首次章节、最近章节、关系类型序列、变化次数和证据数量。后续应将有向语义纳入聚合键，避免把“A 暗恋 B”错误等同于“B 暗恋 A”。

## 7. 章节差异算法

匹配按以下顺序执行：

1. **明确章号**：将“第500章”“第五百章”等归一到稳定章号。
2. **规范标题**：统一全半角、空白、中文数字和标点。
3. **正文哈希**：SHA-256 完全一致时认定正文未变，可识别重命名或移动。
4. **确定性相似度**：结合标题相似度、字数差异、首尾指纹、分块哈希重合率和相邻章节位置。

最终状态为：

- `unchanged`
- `added`
- `modified`
- `deleted`
- `renamed`
- `moved`
- `ambiguous`

自动匹配必须采用保守阈值。多个候选得分接近、章节识别数量变化过大或无法稳定判断时，标为 `ambiguous`，不得自动撤销旧结果。

首期只实现明确章号、规范标题和正文哈希；确定性相似度放到第三期。

## 8. 分析结果切换与事务

修改章节时不得先删除旧结果。正确流程为：

1. 新事件以 `staging` 状态写入。
2. 校验人物引用、关系端点、章节归属、证据位置和任务完整性。
3. 所有必需章节成功后开始数据库事务。
4. 将被替换章节的旧事件标为 `superseded`。
5. 将新事件标为 `active`。
6. 重聚合受影响人物和人物对。
7. 将候选原文版本和分析运行切换为正式状态。
8. 提交事务。

失败时回滚事务，旧正式图谱保持可用。成功章节的暂存结果保留供失败重试复用，避免重复调用模型。

## 9. 局部重聚合

增量更新只重算受影响范围：

1. 收集被替换或删除章节旧事件涉及的人物和人物对。
2. 收集新增或修改章节新事件涉及的人物和人物对。
3. 合并为受影响集合。
4. 从所有 `active` 事件重新计算这些人物和关系边。
5. 人物没有任何有效提及后才移除或归档节点。

完全重建则在独立运行空间生成完整聚合结果，完成后整体切换。

第一期尚未引入人物提及和关系事件表时，完全重建使用“运行级聚合快照”作为过渡方案：新运行的节点和边写入带 `analysis_run_id` 的影子结果表，或写入等价的运行隔离表；成功后切换项目的正式 `analysis_run_id`。禁止把第一期重建结果直接追加到当前正式 `nodes` 和 `edges`。第三期事件表上线后，运行级聚合快照改为由事件生成的派生缓存。

## 10. 模型输出契约

新的抽取结果使用原子事件结构：

```json
{
  "characters": [
    {
      "name": "韩立",
      "aliases": ["韩老魔"],
      "sect": "黄枫谷",
      "evidence": "原文短句",
      "confidence": 0.96
    }
  ],
  "relationship_events": [
    {
      "source": "韩立",
      "target": "南宫婉",
      "type": "营救",
      "description": "韩立冒险救出南宫婉",
      "direction": "source_to_target",
      "evidence": "原文短句",
      "confidence": 0.91,
      "event_order": 3
    }
  ]
}
```

后端必须执行：

- 结构和字段长度校验。
- 关系端点存在性校验。
- 证据文本确实存在于当前输入章节的校验。
- offset 由后端定位，模型不得直接决定可信 offset。
- 人物稳定 ID 由系统生成，不再依赖模型输出全局拼音 ID。
- 同一章节重复重试使用幂等键，禁止重复写入同一事件。

## 11. API 设计

### 上传候选版本

```http
POST /api/projects/{pid}/document-versions
```

返回版本 ID、全文哈希、字数、章节数和上传状态。

### 获取版本列表

```http
GET /api/projects/{pid}/document-versions
```

### 比较候选版本

```http
POST /api/projects/{pid}/document-versions/{version_id}/compare
```

返回各类差异章节和推荐模式。

### 创建分析运行

```http
POST /api/projects/{pid}/analysis-runs
```

请求至少包含：

```json
{
  "document_version_id": "version-id",
  "mode": "incremental",
  "chapter_ids": [],
  "model_id": "model-id",
  "prompt_version": "relationship-v2"
}
```

### 查询、控制和重试

```http
GET  /api/projects/{pid}/analysis-runs/{run_id}
PATCH /api/projects/{pid}/analysis-runs/{run_id}
POST /api/projects/{pid}/analysis-runs/{run_id}/retry
```

正常分析完成后系统自动激活；只有在需要人工复核歧义章节时才等待用户确认。

## 12. 兼容与迁移

### 12.1 旧项目

旧项目标记为 `legacy_aggregate`，继续使用现有 `nodes` 和 `edges` 展示。第一次选择智能增量时提示：

> 当前项目缺少逐章分析来源。首次启用智能更新需要执行一次基线重建。

基线重建成功后：

- 新事件成为事实源。
- `nodes` 和 `edges` 从事件重新生成。
- 别名映射继续保留。
- 旧聚合结果作为只读快照保留到用户确认新版无误。

### 12.2 `project_text`

迁移时为每个已有 `project_text` 创建 V1 `document_version` 和 `document_content`。已有图谱仍标记为旧聚合分析，不假设它与 V1 完全同步。

### 12.3 小文件路径

取消“≤100KB 只放前端，大文件才上传后端”的分叉。所有文件均上传为候选版本；前端是否展示全文只影响 UI，不影响数据来源。

任务请求不再携带全文，只携带 `document_version_id`。旧接口在过渡期可以保留，但创建新式分析运行时必须拒绝缺少版本 ID 的请求。

## 13. 异常与保护规则

- **相同文件**：全文哈希相同，不创建分析任务。
- **运行中上传新版**：允许创建候选版本，但运行任务继续读取其绑定版本。
- **章节结构变化过大**：默认推荐完全重建，并要求二次确认后才能使用增量。
- **原文与分析版本不同**：页面持续显示“未同步”，禁止伪装为最新分析。
- **模型或提示词变化**：通过 `analysis_config_hash` 判断，需要重算时不能以“原文未变化”为由跳过。
- **部分失败**：不激活不完整的新版本，只重试失败章节。
- **证据校验失败**：事件进入失败记录，不进入正式聚合。
- **存储空间不足**：候选版本上传或暂存结果写入失败时，不影响正式版本。

## 14. 分阶段实施

### 第一期：安全更新与完全重建

1. 统一大小文件上传路径。
2. 增加原文版本、内容和全文哈希。
3. 任务绑定原文版本。
4. 增加相同文件判断。
5. 增加安全完全重建。
6. 修复小文件文本被任务接口忽略的问题。
7. 上传新版后不再自动覆盖正式原文。
8. 增加运行级聚合快照或等价影子表，确保新结果完成前不写入当前正式图谱。

验收结果：系统不再因重复全量分析污染现有正式图谱。

### 第二期：纯末尾追加

1. 保存章节及章节哈希。
2. 识别纯末尾追加。
3. 自动生成新增章节列表。
4. 只为新增章节创建任务。
5. 发现中间修改、删除或歧义时禁止追加模式。

验收结果：连载小说追加章节无需重新分析旧章节。

### 第三期：章节级智能增量

1. 增加人物提及和关系事件表。
2. 升级模型输出契约。
3. 实现修改章节暂存替换。
4. 实现删除章节结果撤销。
5. 实现局部重聚合。
6. 增加指定章节重算和差异确认界面。

验收结果：中间修改和删除不会遗留旧结论，也不会重复累计关系次数。

### 第四期：历史版本管理

1. 查看历史原文和分析版本。
2. 版本摘要对比。
3. 回退正式版本。
4. 版本级导入导出和清理策略。

## 15. 测试与验收

### 文件和章节

- 相同文件重复上传不创建任务。
- 纯末尾新增只分析新增章节。
- 中间插入章节不会导致后续章节全部误判为修改。
- 修改正文、标题、顺序和删除章节均得到正确分类。
- GB18030、UTF-8、小文件和大文件行为一致。

### 任务

- 新版上传不影响运行中的旧版本任务。
- 暂停、刷新恢复、自动重试和人工失败重试始终读取绑定版本。
- 同一章节的重试具有幂等性。
- 失败任务不会激活候选版本。
- 成功章节的暂存结果在重试时不重复调用模型。

### 数据

- 修改章节不会让 `occurrence` 重复增加。
- 删除章节后，只有该章支持的关系才会消失。
- 其他章节仍支持同一关系时，聚合边继续存在。
- 人物没有任何有效提及后才移除。
- 别名映射在重聚合和版本切换后保持有效。
- 有向关系不会因端点排序而丢失语义。

### 原子切换

- 切换成功后，原文版本、分析运行和聚合图谱一致。
- 切换事务失败时，旧正式版本仍完整可用。
- 页面任何时候都能准确显示原文版本与分析版本是否同步。

## 16. 风险与取舍

- SQLite 保存多个长篇版本会增加磁盘占用，需要在第四期增加归档和清理策略。
- 章节识别质量决定增量匹配质量；无法可靠匹配时必须倾向完全重建。
- 事件化数据量显著高于当前聚合边，需要为 `project_id`、`chapter_id`、`analysis_run_id` 和人物对建立索引。
- 证据文本带来额外空间开销，应限制长度并优先保存定位信息。
- 基线重建成本较高，但这是从不可追溯旧数据迁移到可靠增量模型的必要一次性成本。

## 17. 最终决策

采用“原文版本 + 章节哈希 + 分析运行 + 原子关系事件 + 派生聚合图谱”的架构。

实施顺序固定为：

1. 安全完全重建。
2. 纯末尾追加。
3. 章节级智能增量。
4. 历史版本管理。

禁止在现有聚合 `edges` 表上直接实现自动修改和删除。旧《凡人》项目首次使用章节级增量时必须完成一次基线重建。
