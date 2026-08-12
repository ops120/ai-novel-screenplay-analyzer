# AI 长篇内容智能研判底座：全面 API 设计

## 1. API 定位

当前项目演进为可独立使用的“AI 长篇内容智能研判底座”。它保留自己的 Web UI，同时向创作系统及未来其他客户端提供完整 API。

API 目标：

- 覆盖 UI 所需的全部核心研判能力，不把客户端逼到数据库层；
- 适配百万字长文本和数小时后台任务；
- 结果可分页、可追溯、可版本化、可缓存；
- 网络重试安全，客户端断线不影响任务；
- API 演进不要求两个系统同步发布；
- 分析结果是观察，不替外部系统作创作事实决策。

## 2. 系统部署

```text
创作系统 Web UI ──→ 创作系统 API/SQLite
       │
       └──── HTTP / SSE ────→ 研判底座 API/SQLite
                                  └─ 研判底座独立 Web UI
```

默认本地地址可以保持可配置，例如 `http://127.0.0.1:28000`。所有公共端点位于 `/api/v1`；现有未版本化 `/api/*` 在迁移期保留为兼容层，但不得成为新客户端契约。

## 3. API 设计原则

1. 资源使用不可猜测的字符串 ID；
2. 时间使用 ISO 8601 UTC，章节序号与章节标题分开；
3. 大文本先建 Source，再异步 Analysis Job；
4. 所有创建任务端点支持 `Idempotency-Key`；
5. 所有结果携带 `input_hash`、`result_version` 和 `analysis_run_id`；
6. 列表使用游标分页，不使用深 offset；
7. PATCH 使用明确可变字段和乐观版本号；
8. 删除默认软删除，彻底清除使用独立 purge 操作与强确认；
9. 错误采用统一机器码，不让客户端解析中文 message；
10. 密钥永不通过读取 API 返回原值。

## 4. 服务发现与连接诊断

### `GET /api/v1/health`

返回进程、数据库和后台任务循环健康状态。健康不代表所有模型可用。

### `GET /api/v1/version`

返回：

```json
{
  "service": "narrative-analysis-platform",
  "service_version": "3.0.0",
  "api_versions": ["v1"],
  "instance_id": "instance_xxx",
  "schema_version": 12
}
```

### `GET /api/v1/capabilities`

客户端不应根据版本号猜功能。返回能力和限制：

```json
{
  "capabilities": {
    "chapter_detection": "1.0",
    "entity_extraction": "1.1",
    "relationship_graph": "1.2",
    "relationship_evolution": "1.0",
    "aliases": "1.0",
    "evidence_spans": "0.5",
    "confidence_scores": "0.5",
    "task_events": "1.0"
  },
  "limits": {
    "max_inline_text_bytes": 1048576,
    "max_upload_bytes": 524288000,
    "max_concurrency": 8
  }
}
```

### `POST /api/v1/diagnostics/connection`

执行轻量自检：数据库、后台循环、选定模型、写入临时分析资源后清理。返回分项结果，不回显密钥。

## 5. 客户端与访问控制

本地单用户也需要明确调用方身份，避免任意网页访问本机 API。

### `POST /api/v1/clients/pairing-codes`

由底座 UI 生成短时配对码。

### `POST /api/v1/clients/pair`

创作系统使用配对码换取本机服务令牌。令牌支持作用域：

- `analysis:read`
- `analysis:write`
- `tasks:control`
- `models:use`
- `exports:read`
- `feedback:write`

令牌只显示一次并由客户端安全保存。提供客户端列表、撤销和最近使用时间。若首版不实现令牌，也必须限制 loopback、严格 CORS 和随机启动密钥，不能裸开放写接口。

## 6. 分析项目资源

### 端点

- `POST /api/v1/projects`
- `GET /api/v1/projects`
- `GET /api/v1/projects/{project_id}`
- `PATCH /api/v1/projects/{project_id}`
- `DELETE /api/v1/projects/{project_id}`
- `POST /api/v1/projects/{project_id}:restore`
- `POST /api/v1/projects/{project_id}:purge`

项目支持 `external_refs`，创作系统可写入自己的 project/branch ID，但底座不解释这些 ID。

## 7. 文本源与不可变版本

### 资源

```text
Project
└─ Source：作品、卷、单元、章节或规划文本
   └─ SourceVersion：一次不可变文本快照
```

### 端点

- `POST /api/v1/projects/{project_id}/sources`
- `GET /api/v1/projects/{project_id}/sources`
- `GET /api/v1/sources/{source_id}`
- `POST /api/v1/sources/{source_id}/versions`
- `GET /api/v1/sources/{source_id}/versions`
- `GET /api/v1/source-versions/{version_id}`（默认只返回元数据）
- `GET /api/v1/source-versions/{version_id}/content`
- `POST /api/v1/uploads`（大文件分块或流式上传）

创建版本时返回 SHA-256 内容哈希。相同 Source 下相同哈希可幂等复用。正文修订永不原地覆盖。

Source 类型：`manuscript`、`volume`、`arc`、`chapter`、`scene`、`plan`、`custom`。底座只将类型作为分析提示和过滤元数据，不拥有创作系统状态。

## 8. 章节检测与文本切片

- `POST /api/v1/source-versions/{version_id}/chapter-detection-jobs`
- `GET /api/v1/chapter-detection-jobs/{job_id}`
- `GET /api/v1/chapter-detection-jobs/{job_id}/candidates`
- `PUT /api/v1/source-versions/{version_id}/chapter-boundaries`
- `GET /api/v1/source-versions/{version_id}/chapters`
- `GET /api/v1/source-versions/{version_id}/chunk-preview`

章节候选包含标题、序号、起止位置、规则来源和置信度。客户端确认后的边界作为一个版本保存，不修改原文。

## 9. 分析任务 API

统一任务端点：

- `POST /api/v1/analysis-jobs`
- `GET /api/v1/analysis-jobs/{job_id}`
- `GET /api/v1/analysis-jobs?project_id=&status=&cursor=`
- `PATCH /api/v1/analysis-jobs/{job_id}`
- `POST /api/v1/analysis-jobs/{job_id}:pause`
- `POST /api/v1/analysis-jobs/{job_id}:resume`
- `POST /api/v1/analysis-jobs/{job_id}:cancel`
- `POST /api/v1/analysis-jobs/{job_id}:retry-failed`
- `DELETE /api/v1/analysis-jobs/{job_id}`（只删除任务记录，不删结果）

创建请求：

```json
{
  "project_id": "ap_xxx",
  "source_version_ids": ["sv_xxx"],
  "analysis_profile": "relationship_review",
  "scope": {"chapter_from": 128, "chapter_to": 128},
  "model_ref": "model_xxx",
  "options": {
    "chunk_size": 5000,
    "concurrency": 4,
    "extract_evidence": true
  },
  "external_refs": {
    "creator_project_id": "project_xxx",
    "branch_id": "main",
    "revision_id": "rev_xxx"
  }
}
```

分析配置 `analysis_profile`：

- `import_baseline`
- `plan_preflight`
- `chapter_review`
- `arc_review`
- `volume_audit`
- `relationship_only`
- `custom`

任务状态：`queued`、`running`、`pausing`、`paused`、`completed`、`completed_with_failures`、`failed`、`cancelled`。不能用 completed 掩盖失败切片。

进度包含阶段、总切片、已完成、成功、失败、限流次数、当前并发、是否降级、估算费用和心跳时间。

## 10. 事件与进度流

### `GET /api/v1/events?after={cursor}`

使用 Server-Sent Events 推送：

- `job.created`
- `job.progress`
- `job.paused`
- `job.completed`
- `job.failed`
- `result.published`
- `project.deleted`
- `model.unavailable`

事件包含单调递增 cursor。客户端断线后带 `after` 恢复；事件保存期限写入 capabilities。无法使用 SSE 时，客户端轮询 Job，并使用 `ETag/If-None-Match` 降低开销。

## 11. 结果集与版本

任务成功产生不可变 ResultSet：

- `GET /api/v1/analysis-jobs/{job_id}/result`
- `GET /api/v1/result-sets/{result_set_id}`
- `GET /api/v1/result-sets/{result_set_id}/coverage`
- `GET /api/v1/result-sets/{result_set_id}/warnings`

ResultSet 包含输入哈希、分析配置、模型引用、提示模板版本、结果版本、覆盖率、失败切片和生成时间。重新分析创建新 ResultSet，不覆盖旧结果。

## 12. 人物、势力与实体 API

- `GET /api/v1/result-sets/{id}/entities`
- `GET /api/v1/entities/{entity_id}`
- `GET /api/v1/entities/{entity_id}/mentions`
- `GET /api/v1/entities/{entity_id}/profile`
- `GET /api/v1/entities:resolve?name=&result_set_id=`

筛选支持类型、章节范围、最少出现次数和搜索词。人物档案是分析派生视图，必须返回 result_set_id。

## 13. 人物关系 API

- `GET /api/v1/result-sets/{id}/relationships`
- `GET /api/v1/relationships/{relationship_id}`
- `GET /api/v1/relationships/{relationship_id}/evidence`
- `GET /api/v1/result-sets/{id}/relationship-graph`
- `GET /api/v1/result-sets/{id}/relationship-evolution`
- `GET /api/v1/result-sets/{id}/relationship-pairs/{entity_a}/{entity_b}`

共同查询参数：

- `chapter_from/chapter_to`
- `entity_ids`
- `min_occurrence`
- `relationship_type`
- `include_evidence`
- `cursor/limit`

Graph API 返回面向渲染的子图，但不把 G6 私有格式设为唯一协议。标准字段为 nodes/edges/meta；布局坐标作为可选 view 数据。

关系结果至少返回 `raw_label`。底座增强后可返回 `objective_roles`、方向态度、公开表现、强度、变化原因和置信度；客户端依据 capabilities 判断字段可用性。

## 14. 别名与实体校对 API

- `GET /api/v1/projects/{project_id}/aliases`
- `POST /api/v1/projects/{project_id}/aliases`
- `DELETE /api/v1/projects/{project_id}/aliases/{alias_id}`
- `GET /api/v1/result-sets/{id}/alias-candidates`
- `POST /api/v1/result-sets/{id}/entity-merge-proposals`
- `POST /api/v1/entity-merge-proposals/{id}:accept`
- `POST /api/v1/entity-merge-proposals/{id}:reject`

接受别名或合并会产生新校对版本和派生 ResultSet，不原地篡改历史分析。需要支持同名人物拆分和撤销。

## 15. 证据 API

- `GET /api/v1/evidence-spans/{evidence_id}`
- `POST /api/v1/evidence-spans:batch-get`
- `GET /api/v1/source-versions/{version_id}/excerpt?start=&end=&context=`

证据包含 source_version_id、字符起止、章节、片段哈希。默认 excerpt 有长度上限，避免客户端意外拉取整部原稿。若当前结果只有章节级证据，明确 `granularity: chapter`。

## 16. 比较与研判 API

底座可以提供文本观察与图谱比较，但不拥有创作系统正式状态。

- `POST /api/v1/comparison-jobs`
- `GET /api/v1/comparison-jobs/{job_id}`
- `GET /api/v1/comparison-result-sets/{id}/findings`

比较输入可以是两个或三个 ResultSet，或客户端提供的外部关系快照：

```text
历史正文分析结果
计划文本分析结果
待审正文分析结果
```

返回新增/消失关系、标签变化、人物缺失、网络结构变化和证据。涉及正式状态、锁定规则和章节是否提交的最终判断仍在创作系统完成。

## 17. 反馈 API

- `POST /api/v1/findings/{finding_id}/feedback`
- `POST /api/v1/observations/{observation_id}/feedback`
- `GET /api/v1/projects/{project_id}/feedback-summary`

反馈类型：正确、误报、别名错误、关系解释错误、证据不足、作者有意安排。反馈用于项目级校准和评估，不默认上传为公共训练数据。

## 18. 模型 API

- `GET /api/v1/models`
- `POST /api/v1/models`
- `PATCH /api/v1/models/{model_id}`
- `DELETE /api/v1/models/{model_id}`
- `POST /api/v1/models/{model_id}:test`
- `GET /api/v1/model-profiles`
- `PUT /api/v1/model-profiles/{profile_id}`

读取模型只返回 `has_api_key`，绝不返回密钥。创作系统可以引用底座模型 ID，但不能取走底座 Key。两个系统是否使用相同供应商由用户分别配置。

## 19. 维护与数据完整性 API

维护操作同样是异步 Job，不能让客户端拼装删除/重建步骤：

- `POST /api/v1/projects/{project_id}/maintenance-jobs`
- `GET /api/v1/maintenance-jobs/{job_id}`
- `GET /api/v1/projects/{project_id}/integrity-report`

维护配置：

- `deduplicate_entities`
- `remove_orphan_relationships`
- `rebuild_alias_view`
- `rebuild_result_indexes`
- `verify_source_hashes`
- `database_integrity_check`

默认先 dry-run 返回影响数量；会改变数据的维护任务必须指定预期项目 revision。维护产生新结果版本或审计记录，不能静默改写客户端正在使用的 ResultSet。

## 20. 导入导出与备份 API

- `POST /api/v1/import-jobs`
- `POST /api/v1/export-jobs`
- `GET /api/v1/export-jobs/{job_id}/download`
- `POST /api/v1/backup-jobs`
- `POST /api/v1/restore-jobs`

导出格式包括标准 JSON、关系 CSV、Graph JSON、分析报告 Markdown。导出清单包含 schema_version 和校验和，不包含 API Key。完整备份与通用数据导出分开授权。

## 21. 统一错误模型

```json
{
  "error": {
    "code": "SOURCE_VERSION_MISMATCH",
    "message": "输入正文版本与任务绑定版本不一致",
    "retryable": false,
    "request_id": "req_xxx",
    "details": {"expected_hash": "...", "actual_hash": "..."}
  }
}
```

核心错误码：

- `AUTH_REQUIRED / SCOPE_DENIED`
- `RESOURCE_NOT_FOUND / RESOURCE_GONE`
- `VERSION_CONFLICT / SOURCE_VERSION_MISMATCH`
- `CAPABILITY_NOT_SUPPORTED`
- `MODEL_NOT_REGISTERED / MODEL_UNAVAILABLE`
- `PAYLOAD_TOO_LARGE`
- `RATE_LIMITED`
- `JOB_NOT_CONTROLLABLE / JOB_ALREADY_TERMINAL`
- `PARTIAL_RESULT`
- `VALIDATION_FAILED`
- `INTERNAL_ERROR`

HTTP 状态遵循语义；429/503 返回 Retry-After。message 用于人读，客户端只按 code 分支。

## 22. 幂等、并发与缓存

- POST 创建类端点接受 `Idempotency-Key`，服务端至少保留 24 小时映射；
- 同一键但请求体哈希不同返回 409；
- PATCH 携带 `If-Match` 或 revision，冲突返回 412/409；
- GET 结果支持 ETag；不可变 ResultSet 可长期缓存；
- 客户端取消请求不等于取消后台 Job；取消必须调用 action 端点；
- 相同 SourceVersion + Profile + Options + Model/Prompt 版本可命中分析缓存，但响应必须披露 `cache_hit`。

## 23. API 版本与弃用

- URL 主版本 `/api/v1` 只在破坏性变更时升级；
- 新增字段保持向后兼容，客户端忽略未知字段；
- capabilities 负责细粒度能力协商；
- 弃用端点返回 `Deprecation`、`Sunset` 和替代链接；
- 一个主版本至少保留一个稳定发布周期；
- OpenAPI JSON 由底座公开在 `/api/v1/openapi.json`，作为契约测试依据；
- 提供变更日志和迁移说明，不要求创作系统读取底座源码。

## 24. 安全与隐私

- 默认只监听 loopback；开放局域网需要显式配置 TLS、令牌和来源白名单；
- CORS 默认只允许已配对客户端来源；
- 请求日志不记录正文、Authorization 和 API Key；
- 正文日志采用 ID、字节数和哈希；调试正文日志必须显式开启并提示风险；
- 上传限制、JSON 深度、字段长度和分页上限由服务端执行；
- Source 文本被视为不可信数据，防止其内容充当系统提示；
- purge、恢复和客户端撤销写审计日志。

## 25. 可观测性

- 每个请求返回 `X-Request-Id`；
- Job 记录阶段耗时、模型调用、Token、费用、重试和失败切片；
- `GET /api/v1/metrics/summary` 提供适合 UI 的本地摘要；
- 调试包可导出脱敏配置、版本、任务元数据和错误，不包含原稿与密钥，除非用户逐项授权。

## 26. 全面 API 的完成定义

“全面 API”不等于简单把现有数据库 CRUD 暴露出去。满足以下条件才算完成：

1. 研判底座 UI 的核心业务能力均可由公开 API 实现；
2. 新创作系统不需要数据库路径、内部表名或 Python 模块；
3. 百万字导入、任务运行、进度恢复和分页结果不依赖单个长连接；
4. 每个结果能追溯到输入版本、模型和分析任务；
5. 网络重试不会创建重复任务或费用；
6. 版本与能力可以在运行时协商；
7. 关系图、人物档案、关系演化、别名和证据都有正式资源端点；
8. 两个系统可分别升级、备份、启动和停止；
9. API 合同具备 OpenAPI、示例、错误码和自动契约测试；
10. 任何调用都不能绕过作者确认去修改创作系统正式状态。

## 27. 当前 API 基线与迁移矩阵

以下矩阵区分“当前已有能力”和“目标公共契约”。目标端点不是对现状的虚假声明。

| 当前未版本化端点/能力 | `/api/v1` 目标 | 处理方式 |
|---|---|---|
| `/api/projects` | `/api/v1/projects` | 保留业务能力，统一资源格式、分页、软删除和 external_refs |
| `/api/projects/{pid}/text` | Sources / SourceVersions | 从每项目单一可覆盖文本升级为不可变文本版本 |
| `/api/projects/{pid}/chapters` | chapter detection/boundaries | 分离候选检测与作者确认边界；增加置信度和版本 |
| `/api/projects/{pid}/chunk-metas` | chunk preview + Job 内部分片 | 预览公开，实际切片成为任务内部实现，不让客户端自行拼正文 |
| `/api/projects/{pid}/analyze` | `/api/v1/analysis-jobs` | 从同步语义迁移为统一异步任务入口 |
| `/api/projects/{pid}/tasks` | `/api/v1/analysis-jobs` | 复用现有后台任务、暂停/恢复/重试与降并发能力 |
| `/api/tasks/{task_id}/retry` | `{job_id}:retry-failed` | 保留失败索引重试，增加幂等键和明确终态 |
| `/api/projects/{pid}/data` | ResultSet entities/relationships/graph | 从项目当前聚合结果升级为不可变结果版本和分页资源 |
| `/api/projects/{pid}/aliases` | aliases + merge proposals | 保留别名能力，增加候选、同名拆分、校对版本和撤销 |
| `/api/projects/{pid}/cleanup` | maintenance jobs | 保留去重与孤立关系清理，升级为 dry-run、审计和不可变结果版本 |
| `/api/projects/{pid}/failure` | Analysis Job coverage/failed chunks | 失败切片归入统一任务结果，不再维护项目级第二份失败真相 |
| `/api/projects/{pid}/export` | export jobs | 大项目导出异步化，增加格式、清单、校验和和下载期限 |
| `/api/projects/import` | import jobs | 异步导入、版本校验和错误报告 |
| `/api/llm-models` | `/api/v1/models` | 保留多模型配置，读取不回显 Key，增加 profile/capability |
| `/api/task-progress` | 兼容层，最终由 Jobs + events 替代 | 不再形成第二套进度真相 |
| 当前关系 `chapter/occurrence` | relationship evolution | 先兼容章节级轨迹，后增强方向、证据、置信度和多维关系 |
| 当前无证据字符位置 | Evidence API | 新增；未实现前必须声明 `granularity: chapter` |
| 当前无 SSE 事件 | `/api/v1/events` | 新增；首版可轮询兼容，但需游标/ETag 后再宣称事件能力 |
| 当前无客户端配对 | clients/pair | 新增；至少先实现 loopback + CORS + 启动密钥 |
| 当前无 Comparison Job | comparison jobs | 新增；P0 可先由创作系统比较，底座随后提供通用比较服务 |

## 28. API 建设顺序

### API P0：可安全接入

- `/api/v1` 版本、健康、能力发现和统一错误；
- Projects、不可变 SourceVersion、Analysis Jobs；
- 人物、关系、图谱、关系演化、别名和任务控制；
- 项目完整性报告和现有 cleanup 的版本化维护接口；
- 输入哈希、结果版本、分页、幂等创建；
- loopback 安全、CORS、OpenAPI 和契约测试。

完成后，新创作系统可以使用现有核心研判能力，并且不访问数据库。

### API P1：完整长任务体验

- 大文件/分块上传；
- SSE 任务事件与断线游标恢复；
-异步导入、导出和备份；
- 证据字符位置、批量证据读取；
- 客户端配对、作用域和撤销。

### API P2：高级研判平台

- 方向态度、公开表现、强度和关系变化原因；
- Comparison Jobs 与结构趋势；
- 反馈校准、误报统计；
- 单元/全卷聚合研判；
- 更完整的可观测性和脱敏诊断包。

P0/P1/P2 表示 API 底座建设优先级，不改变创作系统产品版本号。能力未发布前，`/capabilities` 必须返回缺失或低版本，客户端不能依据路线图假装可用。
