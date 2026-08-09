# 小说剧本智能分析工作台（AI 长篇内容智能研判系统）产品需求文档（PRD）

> 本文档描述当前主线能力、`codex/entity-resolution-safety` 分支能力及发布门槛。分支中的实现只有在验收项全部通过并合入主线后，才构成已发布功能。

## 1. 文档信息

| 项 | 内容 |
| --- | --- |
| 产品名称 | 小说剧本智能分析工作台（AI 长篇内容智能研判系统） |
| 文档版本 | v1.1（现状对齐稿） |
| 更新日期 | 2026-08-10 |
| 当前状态 | 安全实体消歧分支开发、验证与终审完成，尚未合入 `main` |
| 作用 | 统一产品边界、已实现能力、分支能力与发布门槛 |

### 1.1 状态口径

| 状态 | 含义 |
| --- | --- |
| 主线已实现 | 已在当前主线代码中提供，不依赖安全实体消歧分支 |
| 分支已实现待整体验收 | 分支代码、专项测试和终审结果已存在，但尚未完成全部发布门槛或合入主线 |
| 部分实现未接线 | 底层模块或组件已存在，但尚无完整用户入口或端到端验证 |
| 未实现 | 当前代码不提供该能力，不作为功能承诺 |

测试数量仅作为指定提交的验证快照，不作为长期产品能力定义。

## 2. 产品概述

### 2.1 定位

面向长篇小说、剧本与改编项目的分析工作台：自动梳理人物关系、章节脉络与关系演变，支持多模型接入、长任务断点恢复和本地优先部署。

> 不是替你读小说，而是让团队读同一本小说。

### 2.2 目标用户

- 出版编辑：快速梳理人物关系、验证剧情逻辑、准备立项与编辑意见。
- 影视开发与制片：基于原文建立角色、势力与关系全景，辅助改编决策。
- 版权评估：快速形成项目底稿、人物、关系统计与指标数据。

### 2.3 运行与隐私边界

- 产品是本机浏览器访问的 Web 应用：FastAPI 后端 + React/Vite 前端，项目数据默认保存在本地 SQLite。
- “本地存储”不等于“分析数据不出站”。使用外部 LLM 时，文本切片、系统提示和请求元数据会发送到用户配置的模型服务端点；完全不出站需要配置本地或可信私有模型端点。
- 当前产品没有内置多用户认证、租户隔离或细粒度授权，只适合可信单机或受控内网。默认监听 `127.0.0.1`；扩大监听范围时，部署方必须自行增加访问控制和网络隔离。
- API Key 存在本地 SQLite 中，应用本身不提供数据库静态加密承诺；其保护依赖操作系统账户、文件权限和磁盘加密。

## 3. 典型场景

1. 立项梳理：导入原文 → 自动识别章节 → 提交分析任务 → 在关系全景中查看人物、势力、关系和章节分布。
2. 人物消歧：发现“鲁卫英 / 璇玑子”类不同称呼，对候选进行人工复核与决策，不改写原始图数据。
3. 关系演变检验：跟踪同一对人物在不同章节的关系变化，复核剧情脉络。

## 4. 功能总览

| 模块 | 说明 | 当前状态 |
| --- | --- | --- |
| 项目库 | 多项目创建、重命名、切换、搜索、导入导出、删除 | 主线已实现 |
| 文本导入与章节识别 | 粘贴/上传、编码检测、自动分章与上下文切片 | 主线已实现 |
| 分析任务 | 后台任务、暂停/继续/重试、刷新恢复、切片并发调节 | 主线已实现；并发原子性与跨 event-loop 门控待加固 |
| IP 关系全景 | AntV G6 人物/势力/关系图，模式、章节范围和预览限量筛选 | 主线已实现 |
| 人物档案 | 关系数、出现章节、关键事件、可追溯关系 | 主线已实现 |
| 关系演化时间线 | 同一对人物跨章节关系变化轨迹 | 主线已实现 |
| 安全实体消歧后端 | 非破坏性持久化、候选扫描、版本化决策、投影、撤销和审计 | 分支已实现待整体验收 |
| 安全实体消歧前端 | API、状态层、疑似人物入口、复核抽屉和状态保持刷新 | 分支已实现待整体验收 |
| 模型管理 | OpenAI-compatible / 火山方舟 / 阿里百炼配置、连接测试、默认模型 | 主线已实现 |
| 备份 schema v2 | 明文/加密导出、v1/v2 导入、ID 重映射和事务回滚 | 分支已实现待整体验收 |
| 外观与交互 | 7 套主题、聚焦模式、引导、Toast | 主线已实现 |
| 开发费用预估 | README 历史文本提及的工程量估算功能 | 未实现 |

## 5. 详细功能需求

### 5.1 项目库

**功能描述**：为每部原著或剧本创建独立项目，项目数据保存在本地数据库。

**交互流程**：

1. 创建项目，名称必填；
2. 项目卡片展示名称、节点数、边数和最近更新时间；
3. 支持按名称或 ID 搜索，默认按最近更新降序；
4. 支持重命名、切换和删除。删除项目通过 FK CASCADE 清理文本、图谱、任务和实体消歧数据。

**规则**：项目 ID 是稳定生成的字符串，前端不得以项目名称作为身份依据。

### 5.2 文本导入与章节识别

**功能描述**：

- 两种输入路径：粘贴文本和文件上传。当前前端将 `text.length <= 100 * 1024` 个字符视为小文本路径；该阈值是字符数，不是严格的字节大小。
- 项目原文上传请求体上限为 64 MiB；Pydantic 文本字段另有 6400 万字符上限。中文 UTF-8 可承载字符数取决于实际编码字节数。
- 支持多种编码检测。
- `detectChapterRanges` 支持“第 X 章 / 第 X 回”、中文数字和阿拉伯数字章节。
- `splitTextWithChapterContext` 保留章节信息和切片进度，通过 `lastCompleted` 接续。

**版本规则**：

- 重复 PUT 相同内容是 UPSERT，不增加文本修订号。
- 内容变化增加 `text_revision`，同时推动实体消歧项目状态版本；旧文本修订生成的候选不得在新修订中接受。
- `text_revision`、决策 `version`、`project_generation` 和 scan `generation` 是不同概念：分别标识权威文本修订、决策并发版本、项目事实快照代次和扫描尝试代次。

### 5.3 分析任务

**接口与并发**：

- `POST /api/projects/{pid}/tasks` 创建后台分析、继续或重试任务。
- 设计目标是同一项目同时只有一个 `queued / running / paused` 活动任务。顺序发起创建请求时，第二个请求会返回 409 `task_already_active`；当前“检查后插入”尚无数据库原子唯一约束，并发 POST 的单活动保证仍需加固和验证。
- 单个任务内部允许 1～8 个切片并发，前端默认 2。`STORYMAP_LLM_CONCURRENCY` 默认 3，当前实现提供进程内并发门控，但跨 event-loop 或多进程的全局上限尚未完成验证和加固。
- 不同项目可并行，但仍受上述任务级和 LLM 门控边界约束。
- `POST /api/projects/{pid}/analyze` 是单次分析请求入口，会等待该次 LLM 调用完成，不等同于创建后台任务。

**任务状态**：`queued / running / paused / interrupted / completed / failed / cancelled`。

**恢复规则**：

- 支持暂停、继续、取消和失败切片重试。
- 相同 chunk size 直接复用失败索引；改变 chunk size 时按字符偏移重映射。
- 服务重启时将遗留的活动任务标为 `interrupted`，前端通过本地后端任务状态恢复。
- 分析完成不依赖实体消歧扫描成功；扫描失败不会把已完成分析任务改成失败。

### 5.4 IP 关系全景

**功能描述**：基于 AntV G6 展示人物、势力与关系全景，支持多维度筛选。

**筛选与展示**：

- 视图模式：全部出现 / 多次出现（最少出现 N 次，N 为 2～10）/ 仅出现一次。
- 章节范围：起始章和终止章是两个独立搜索框；章节按可解析章号升序，无法解析的合法章节标记排在最后。
- 图谱范围：默认预览取边顺序中前 5 个不同章节，并应用 150 节点 / 300 边上限；“全部”显示符合其他筛选的完整图谱。
- 边标签支持 1 / 2 / 3 / 5 行切换；超过所选行数时显示省略号，原始完整 label 仍保留在图数据中。
- 支持图例、全屏、孤立节点高亮和点选查看人物档案。

**规则**：章节搜索结果保持章节号顺序；预览与全部切换时清除自定义章节范围，回到相应默认范围。

### 5.5 人物档案

点击图谱中的人物，展示关系数、出现章节、关键事件、可追溯关系及章节洞察。关系记录携带章节和出现次数。

### 5.6 关系演化时间线

- 跟踪同一对人物在不同章节的关系变化；
- 支持全部 / 多次出现 / 仅一次模式；
- 提供前 6 章过滤芯片和当前章节定位；
- 支持抽屉和全屏工作区。

### 5.7 安全实体消歧

#### 5.7.1 当前实现状态

- 后端 schema、不可变 observation、候选扫描、决策、撤销、raw/resolved 投影、HTTP 路由和备份 v2 已在功能分支实现并通过后端测试。
- 前端 API、状态层和 `EntityResolutionReviewDrawer` 已接入 `App.jsx`：“疑似人物 N”入口展示 pending badge，未选项目时禁用。
- 暂聚数据使用正式 `provisionalRawMembers / provisionalRawNodeIds` 字段；抽屉支持 ESC 关闭、焦点圈定与关闭后焦点返回。
- 接受或撤销后的图谱刷新保留工作区状态，并只通过已确认的 `canonicalNodeMap` 重映射选择；暂聚显示映射不作为确认身份。
- 该前端能力只存在于功能分支，尚未发布或合入主线。

#### 5.7.2 术语

- `raw occurrence`：一次切片响应中的人物或关系出现记录，使用稳定幂等键。
- `raw node`：由 occurrence 生成的确定性节点；模型 local ID 只在单次 JSON 响应内有效。
- `canonical mapping`：一个 raw node 到规范人物根的已确认身份映射。
- `verified alias`：经过验证、可在后续精确出现中安全复用的稳定姓名。
- `provisional display group`：同表面名的临时显示组，只减少可见节点，不代表身份已确认。
- `soft blocker`：禁止 AUTO，人工只能显式覆盖并留下审计，例如两节点间已有关系边。
- `hard constraint`：任何映射均不可绕过，例如活动 cannot-link、映射环或验证过的明确不同人物原文。
- alias 所有权冲突是操作级约束：阻止 AUTO 和 `register_alias=true`，但允许有审计的 map-only 人工接受。

#### 5.7.3 安全边界

1. 在消歧流程中，原始人物、关系和原文观察只增不改；接受、拒绝、拆分、撤销和 cleanup 不得重写或删除 raw 图。显式删除整个项目仍按 FK CASCADE 清理项目数据。
2. `raw` 视图保留模型原始结果。`canonicalNodeMap` 只包含已确认身份映射；UI 可通过独立 `provisionalDisplayGroupMap` 做临时显示折叠，但不得把它当成身份事实。
3. AUTO 只有两条入口：
   - 当前权威原文的同一分句中，两个精确人物名命中白名单直接身份句式，并通过 text revision、全局偏移和逐字引文校验；
   - 当前 occurrence 的表面名以唯一、正确、权威 span 精确命中项目内唯一、活动、稳定类型的 verified alias。
4. AUTO 必须没有竞争 occurrence、soft blocker 或 hard constraint。扫描器中的直接身份候选还必须领先同端点次优候选至少 25 分。
5. 否定、误认、冒充、不确定语气、第三方转述、所有格补语和“朋友”等关系表达不得 AUTO。
6. 门派、外观、共同邻居和叙事距离只是软线索；总分本身不能触发 AUTO。
7. 模型提供的 span 必须满足 `surface == raw_chunk[start:end]`。错误 span 不得自动纠正后继续触发 provisional grouping 或 AUTO；未锚定或歧义事实只能安全保存。
8. 模型 local ID 只用于解析当前响应内的边，不能作为跨切片持久身份。
9. provisional display group 不参与别名复用、不同姓名候选扫描或 cannot-link 推导。人工接受一个 occurrence 不得提升整个暂聚组。
10. 接受、拒绝、拆分和撤销必须携带 `expected_version`，在一个事务内进行版本校验、写入审计事件并推进项目状态。

#### 5.7.4 候选计分与扫描

- 分数是 evidence points，不是概率；`pending` 门限为 40。
- 唯一 verified alias：100，满足全部安全条件时具备 AUTO 资格。
- 严格同句直接身份：100，满足全部安全条件时具备 AUTO 资格。
- 有界叙事连续性：全局字符距离 `<= 20_000` 时 `+20`，20,001 及以上为 0。
- 低度共同邻居：`+15`；当前低度阈值为 degree `<= 50`，高频枢纽计 0。
- 同门派 `+5`，描述兼容 `+5`，两者合计最多 `+10`。
- 拼音、编辑距离和 embedding 当前未启用。未来若用于召回，只能计 0 分且不能授予 AUTO 资格。
- 每节点软 pair 召回有界；强证据、冲突和 blocker 不受软候选裁剪影响。
- 每项目同时只允许一个未过期活跃扫描。扫描使用 owner token 和租约；应用结果前必须在同一 CAS 事务中校验 owner、scan generation、project generation、text revision 和全文 hash。过期 lease 可回收。
- 扫描状态独立为 `pending / running / completed / failed`。

#### 5.7.5 复核与决策

- 候选状态：`pending / accepted / rejected / undone`。
- 接受时用户必须选择候选端点之一作为 canonical node；默认只映射当前 source occurrence。
- 可选注册 verified alias，允许类型仅为 `proper_name / birth_name / childhood_name / courtesy_name / dao_name / dharma_name`。
- soft blocker 默认禁止接受；用户明确确认风险、填写原因并发送 `override_blockers=true` 后才可覆盖。hard constraint 永远不可覆盖。
- 拒绝创建 cannot-link。后续扫描不得把该对重新作为 pending 或自动接受；若出现新强证据，只更新 rejected 记录并标记 `new_strong_evidence`。
- 拆分只停用用户明确选择的 provisional memberships，不允许空选择或隐式整组拆分。
- 撤销 accepted 时停用本决策创建的 mapping、alias 及依赖该 alias 的后续自动映射；撤销 rejected 时停用 cannot-link 并重新打开候选；撤销 split 仅在相关 membership 未被后续改动时恢复。

#### 5.7.6 API 契约

| 方法 | 路径 | 关键输入 | 主要结果 |
| --- | --- | --- | --- |
| GET | `/api/projects/{pid}/entity-resolutions?status=pending` | `pending/accepted/rejected/undone/all` | 当前快照候选、暂聚组、summary、version、scan 状态 |
| POST | `/api/projects/{pid}/entity-resolutions/scan` | 无请求体 | 启动一次带租约的确定性扫描 |
| PATCH | `/api/projects/{pid}/entity-resolutions/{rid}` | `action`、`expected_version`；接受可带 `canonical_node_id/register_alias/alias_kind/override_blockers/reason`；拆分带 `source_node_ids` | 版本化接受、拒绝、重开或拆分结果 |
| POST | `/api/projects/{pid}/entity-resolutions/{rid}/undo` | `expected_version`、`reason` | 撤销对应活动决策 |
| GET | `/api/projects/{pid}/data?view=raw|resolved` | `view`，默认 resolved | raw 图或读取时规范投影 |

- 项目或 resolution 不存在返回 404。
- 请求字段或 action 不合法返回 422。
- stale version、候选快照变化、并发决策或 scan CAS 冲突返回结构化 409；客户端必须刷新后由用户重新确认，不得静默重试决定。

#### 5.7.7 鲁卫英 / 璇玑子验收

- 固定文本结构：第 718 章出现鲁卫英自报姓名；约 12,000 字后由南陇侯介绍天极门璇玑子。
- 两个名称不在同一直接身份分句，不得命中 direct AUTO。
- 低度共同邻居南陇侯 `+15`，20,000 字以内叙事连续性 `+20`，同门派与描述兼容 `+10`；高频共同人物韩立 `+0`，合计 `45 / pending`。
- 万法门“璇玑”与天极门“鲁卫英 / 璇玑子”不形成该身份候选，保持独立。
- 人工以 `dao_name` 接受并注册“璇玑子”后，后续具有唯一、正确权威 span 的新 occurrence 才可复用 verified alias。
- 撤销后必须停用本次 alias、mapping 和依赖映射，raw nodes/edges 保持原样。
- 同构改名 fixture 必须得到相同结果，产品和测试不得硬编码“鲁卫英就是璇玑子”。

### 5.8 模型管理

- 支持 OpenAI-compatible、火山方舟和阿里百炼协议；MiniMax M3 等兼容模型可使用 OpenAI-compatible 配置。
- 支持模型增删改查、连接测试和默认模型。
- API Key 不进入 README、源码、版本控制或项目备份，但会保存在本地 SQLite。
- 调用外部模型会把分析所需文本发送到配置的 Base URL，用户应自行评估服务商的数据保留和合规政策。

### 5.9 外观与交互

- 主题共 7 套：商业浅色、水墨、晨读橘光、云岫书卷、日光清晰、夜航墨蓝、远见蓝灰。
- 聚焦模式使用 F 键切换；首次进入可自动启用，用户主动退出后在本地记录。
- ESC 关闭已接线的抽屉和弹层；关键操作使用 Toast 反馈。
- 提供项目、文本、模型、分析四步引导。

### 5.10 导入导出与备份

- schema v2 项目备份包含 project text、raw 图、实体消歧表及嵌套审计引用，不包含 LLM API Key。
- 导出默认返回 Fernet 密文；只有显式 `?format=plaintext` 才返回明文。
- 当前 Fernet key 由 hostname 和 machine-id 派生。只有 hostname 不变且能取得稳定 machine-id 时，才承诺加密备份往返；无法取得稳定 machine-id 时不保证后续解密。跨机器迁移需显式使用明文备份，并按敏感文件保护。
- 支持同一备份重复导入；每次导入创建新的独立项目并重映射所有主键和嵌套引用，不称为幂等导入。
- 缺失引用、映射环、alias 冲突、未知表列或超限数据在 `BEGIN IMMEDIATE` 中整体回滚。
- 旧 schema v1 备份可导入，实体消歧状态默认为空，且不得按 label 合并同名 raw node。

## 6. 非功能需求

### 6.1 性能

- 支持 700 万字以上长篇；图谱默认使用前 5 个不同章节、150 节点、300 边的预览上限控制渲染开销。
- 当前机器对约 796 万字 `op` 项目的实测扫描约 77 秒，前提是存在 `(project_id, raw_node_id)` 索引。该数字是验证快照，不是跨硬件 SLA。
- 扫描算法必须有软 pair 上限、强证据不裁剪、心跳和租约；不得按节点逐个全量扫描 8M 文本。
- 任务断点和失败切片重试保证长文本分析可继续。

### 6.2 安全与可审计

- 消歧操作不修改 raw 图；所有身份决策版本化并保留 before/after、actor、reason、expected/resulting version。
- 409 冲突拒绝旧状态决策，不自动猜测用户意图。
- 默认只监听 loopback；产品不提供内置身份认证。
- 项目数据库和 API Key 默认未由应用做静态加密；部署方负责文件权限、磁盘加密和备份访问控制。
- 外部 LLM 调用属于数据出站；明文备份包含完整敏感项目数据。
- 公开仓库必须忽略数据库、WAL/SHM、密钥、明文备份和开发探针文件。

### 6.3 可靠性与验证快照

截至 2026-08-10 最终代码与浏览器冒烟快照：

- 后端 `unittest discover`：185/185 通过。
- 备份 v2 专项：18/18 通过，并已完成独立审查。
- 前端全量测试：280/280 通过。
- Vite production build：通过。
- `git diff --check`：通过。
- 当前快照尚未合入主线，不能称为已发布基线。

真实浏览器冒烟使用分支服务和 `op` 项目完成：

- 未选择项目时，“疑似人物”按钮禁用。
- 选择 `op` 项目后，入口显示 pending 数量 `2546`。
- 抽屉可以打开和关闭，ESC/关闭操作后焦点返回入口按钮。
- 最终 reload 后没有新增 console error。

## 7. 数据与部署

### 7.1 数据库

- SQLite，默认文件为项目根目录下的 `storymap.db`，可通过 `STORYMAP_DB` 指定绝对路径。
- 基础表包括 `projects / nodes / edges / project_text / tasks / task_chunks / task_progress / llm_models`。
- 实体消歧表包括：
  - `entity_node_observations`
  - `entity_edge_observations`
  - `entity_resolution_evidence`
  - `entity_aliases`
  - `entity_canonical_mappings`
  - `entity_resolution_candidates`
  - `entity_resolution_events`
  - `entity_resolution_state`
  - `entity_resolution_scans`
  - `entity_cannot_links`
  - `entity_provisional_names`
  - `entity_provisional_memberships`
  - `entity_legacy_backfills`
- 所有实体消歧表以 `project_id` 为域并外键关联 `projects(id) ON DELETE CASCADE`。

### 7.2 环境变量

| 变量 | 作用 | 有效默认 |
| --- | --- | --- |
| `STORYMAP_HOST` | 后端监听地址 | `127.0.0.1` |
| `STORYMAP_PORT` | 后端监听端口 | `28000` |
| `STORYMAP_DB` | SQLite 文件路径 | 项目根目录 `storymap.db` |
| `STORYMAP_DB_TIMEOUT` | SQLite 锁等待秒数 | `30` |
| `STORYMAP_LLM_CONCURRENCY` | 当前进程的 LLM 并发配置；跨 event-loop / 多进程全局门控待加固 | `3` |
| `STORYMAP_LLM_CLIENT_TIMEOUT` | LLM SDK 单次 HTTP 超时秒数 | `60` |
| `STORYMAP_LLM_REQUEST_TIMEOUT` | 整个分析请求超时秒数 | `120` |
| `STORYMAP_CORS_ORIGINS` | 逗号分隔的 CORS 精确白名单；设置后覆盖内置列表 | 未设置时允许 `localhost/127.0.0.1` 的 `15173` 与 `5189` |
| `VITE_API_PROXY_TARGET` | Vite `/api` 代理目标 | 标准配置依环境；当前分支回退到 `http://127.0.0.1:28100` |

### 7.3 服务与端口

- 标准开发部署：前端 `15173`，后端 `28000`。
- 当前功能分支 Vite 配置：前端 `15273`，代理到后端 `28100`；后端需以 `STORYMAP_PORT=28100` 启动。
- 标准端口服务仍可能运行旧版本；端口存在不表示安全实体消歧分支已经发布。

## 8. 当前分支状态

- 分支：`codex/entity-resolution-safety`。
- 功能分支已提交并推送至 `origin/codex/entity-resolution-safety`，尚未合入 `main`。
- 后端安全实体消歧、共享持久化、非破坏 cleanup、路由和备份 v2 已实现并通过后端验证。
- 前端复核组件已接入 `App.jsx`，正式暂聚字段、pending badge、ESC/focus 和图谱刷新链路已通过测试及浏览器冒烟。
- 提交范围已完成白名单审计；本地开发探针、启动脚本、真实项目导出和数据库伴随文件不会进入功能分支提交。
- 最终独立审查未发现 Critical、Important 或 Minor 问题；是否合入 `main` 仍由用户另行决定。
- “开发费用预估”没有实现，不作为功能承诺。

## 9. 发布验收门槛

### 9.1 已通过的后端验收

- [x] “鲁卫英 / 璇玑子”得到 `45 / pending`，不自动合并。
- [x] verified alias 和严格同句身份是仅有的 AUTO 入口；朋友、所有格补语、第三方转述、否定和误认不可 AUTO。
- [x] raw nodes/edges 在 scan、接受、拒绝、拆分、撤销和 cleanup 前后保持不变。
- [x] 同一输入重试不增加 occurrence、mapping、candidate、event、version 或 project generation。
- [x] 旧文本修订的候选不可在新修订中接受。
- [x] 暂聚只影响显示；人工接受一个 occurrence 不确认整组。
- [x] resolved 投影保留关系方向、章节、stage 和时间线事实。
- [x] v1/v2 导入、明文及稳定本机身份下的加密往返、重复独立导入和失败回滚通过。
- [x] 后端全量测试通过。
- [x] `App.jsx` 已接入“疑似人物 N”和 `EntityResolutionReviewDrawer`，使用正式 `provisionalRawMembers / provisionalRawNodeIds` 字段。
- [x] pending badge、ESC/focus、关闭后焦点返回和状态保持图刷新通过验证。
- [x] 前端全量测试 280/280 通过。
- [x] Vite production build 和最终 `git diff --check` 通过。
- [x] 真实浏览器冒烟确认未选项目禁用、`op` 显示 2546、抽屉开关与焦点返回，reload 无新增 console error。

### 9.2 尚未通过的发布门槛

- [ ] 为并发创建任务增加原子单项目活动任务约束，并验证并发 POST 不会创建两个活动任务。
- [ ] 加固并验证跨 event-loop / 多进程的全局 LLM 并发门控，或明确部署只使用单进程单 event-loop。
- [x] 通过显式白名单确定交付范围，排除开发探针、临时启动脚本、真实项目导出和数据库伴随文件。
- [x] 完成最终独立审查，Critical / Important / Minor 均为 0。
- [x] 提交并推送功能分支至 `origin/codex/entity-resolution-safety`。
- [ ] 是否合入 `main` 和切换标准服务端口由用户另行决定。
