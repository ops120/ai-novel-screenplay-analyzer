# AI Novel Analyzer — 第三方应用接入文档

> **API Version**: v1.0.0  
> **Base URL**: `http://<host>:28000/api/v1`  
> **OpenAPI Spec**: `GET /api/v1/openapi.json`  
> **协议**: RESTful JSON over HTTP  
> **鉴权**: Bearer Token（配对获取）

---

## 目录

- [快速开始](#快速开始)
- [鉴权](#鉴权)
- [通用约定](#通用约定)
- [端点参考](#端点参考)
  - [健康检查与能力发现](#健康检查与能力发现)
  - [客户端管理](#客户端管理)
  - [项目](#项目)
  - [来源与正文](#来源与正文)
  - [分析任务](#分析任务)
  - [结果集](#结果集)
  - [别名](#别名)
  - [事件流](#事件流)
  - [模型管理](#模型管理)
  - [上传与传输](#上传与传输)
  - [维护作业](#维护作业)
- [错误处理](#错误处理)
- [分页](#分页)
- [幂等写入](#幂等写入)
- [SDK 生成](#sdk-生成)
- [FAQ](#faq)

---

## 鉴权状态（当前版本）

> ⚠️ **当前版本 v1 API 未强制鉴权**：所有端点可直接访问，无需 token。
> 客户端配对（pairing-codes / pair）机制已实现，作为生产环境开启鉴权的准备。
> 下文鉴权章节为未来版本的行为约定，当前对接可跳过 token 步骤直接调用。

## 快速开始

### 30 秒接入示例

```bash
# 1. 创建配对码（首次需要 loopback 或已有 admin token）
curl -X POST http://localhost:28000/api/v1/clients/pairing-codes \
  -H 'Content-Type: application/json' \
  -d '{"name": "my-app", "scopes": ["admin"], "mode": "external"}'

# 响应: {"pairing_code": "abc123...", "expires_at": "..."}

# 2. 用配对码换 token
curl -X POST http://localhost:28000/api/v1/clients/pair \
  -H 'Content-Type: application/json' \
  -d '{"pairing_code": "abc123..."}'

# 响应: {"token": "your-bearer-token", "client_id": "...", "scopes": [...]}

# 3. 用 token 调 API
curl http://localhost:28000/api/v1/projects \
  -H 'Authorization: Bearer your-bearer-token'
```

### 完整分析流程

```bash
TOKEN="your-bearer-token"

# 创建项目
PID=$(curl -s -X POST http://localhost:28000/api/v1/projects \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"name": "我的小说"}' | jq -r '.id')

# 创建来源
SID=$(curl -s -X POST http://localhost:28000/api/v1/sources \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d "{\"project_id\": \"$PID\", \"name\": \"正文\"}" | jq -r '.id')

# 上传正文版本
VID=$(curl -s -X POST "http://localhost:28000/api/v1/sources/$SID/versions" \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"text": "张三拜李四为师..."}' | jq -r '.id')

# 提交分析任务（project_id 是 query 参数）
JID=$(curl -s -X POST "http://localhost:28000/api/v1/analysis-jobs?project_id=$PID" \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"source_version_ids": []}' | jq -r '.id')

# 轮询任务状态
while true; do
  STATUS=$(curl -s "http://localhost:28000/api/v1/analysis-jobs/$JID" \
    -H "Authorization: Bearer $TOKEN" | jq -r '.status')
  echo "Status: $STATUS"
  [ "$STATUS" = "succeeded" ] && break
  sleep 5
done

# 获取结果
curl -s "http://localhost:28000/api/v1/analysis-jobs/$JID/result" \
  -H "Authorization: Bearer $TOKEN" | jq .

# 分页读取实体
curl -s "http://localhost:28000/api/v1/result-sets/$(curl -s "http://localhost:28000/api/v1/analysis-jobs/$JID" -H "Authorization: Bearer $TOKEN" | jq -r '.result_set_id')/entities?limit=50" \
  -H "Authorization: Bearer $TOKEN" | jq .
```

---

## 鉴权（预留，当前未强制）

### 获取 Token

采用 **配对码（Pairing Code）** 机制，不传输明文密码。

```
┌─────────────┐    ① POST /clients/pairing-codes    ┌──────────┐
│  你的应用    │ ──────────────────────────────────→  │  服务端   │
│             │ ←──────────────────────────────────  │          │
│             │    {"pairing_code": "xxx"}            │          │
│             │                                       │          │
│             │    ② POST /clients/pair               │          │
│             │ ──────────────────────────────────→  │          │
│             │ ←──────────────────────────────────  │          │
│             │    {"token": "bearer-token"}          │          │
│             │                                       │          │
│             │    ③ 所有请求带 Bearer token           │          │
│             │ ──────────────────────────────────→  │          │
└─────────────┘                                       └──────────┘
```

### 使用 Token

所有 API 请求（除健康检查外）都需要在 HTTP Header 中携带：

```
Authorization: Bearer <your-token>
```

### Scope 权限

| Scope | 说明 |
|-------|------|
| `projects:read` | 读取项目列表和详情 |
| `projects:write` | 创建/修改/删除项目 |
| `sources:write` | 上传正文 |
| `jobs:write` | 提交分析任务 |
| `results:read` | 读取分析结果 |
| `models:admin` | 管理模型配置 |
| `admin` | 所有权限 |

### 浏览器客户端

浏览器环境使用 `HttpOnly; SameSite=Strict` cookie，无需手动携带 Header。调用 `POST /clients/pair` 时传 `mode: "browser"` 即可自动设置。

---

## 通用约定

### 请求格式

- Content-Type: `application/json`
- 字符编码: `UTF-8`
- 正文文本换行符: `\n`（服务端自动规范化 CRLF）

### 响应格式

**成功响应**：
```json
{
  "id": "proj_abc123",
  "name": "我的项目",
  "created_at": "2026-08-13T06:00:00"
}
```

**集合响应**（分页）：
```json
{
  "items": [...],
  "next_cursor": "eyJpZCI6...",
  "has_more": true
}
```

**错误响应**：
```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "name is required",
    "details": {"field": "name"},
    "request_id": "req_abc123"
  }
}
```

### Request ID

- 客户端可通过 `X-Request-Id` Header 传入自定义请求 ID
- 服务端会校验格式并回显
- 未传入时服务端自动生成 16 字符 hex ID
- 所有响应都携带 `X-Request-Id`

### 时间格式

- ISO 8601: `2026-08-13T06:00:00Z`
- 毫秒时间戳: `1723528800000`（用于 `created_at` 等字段）

---

## 端点参考

### 健康检查与能力发现

#### `GET /health`

基本健康检查。

```bash
curl http://localhost:28000/api/v1/health
# {"status": "ok"}
```

#### `GET /health/live`

进程存活检查（不需要鉴权）。

```bash
curl http://localhost:28000/api/v1/health/live
# {"status": "alive"}
```

#### `GET /health/ready`

就绪检查（验证数据库、迁移版本、worker 状态）。

```bash
curl http://localhost:28000/api/v1/health/ready
# {"status": "ready", "db": "/path/to/storymap.db"}
```

#### `GET /capabilities`

声明当前已实现的功能。客户端应检查此端点确认服务端支持的能力。

```bash
curl http://localhost:28000/api/v1/capabilities
```

响应：
```json
{
  "api_version": "v1",
  "features": {
    "result_sets": true,
    "batch_operations": false,
    "streaming": true,
    "webhooks": false
  }
}
```

> **注意**: `capabilities` 只声明已通过测试的功能，不声明路线图。

#### `GET /api/v1/openapi.json`

获取 OpenAPI 3.0 规范。可用于自动生成客户端 SDK（该端点为完整 URL，不在 v1 router 内）。

```bash
curl http://localhost:28000/api/v1/openapi.json > openapi.json
```

---

### 客户端管理

#### `POST /clients/pairing-codes`

创建配对码。

**请求**：
```json
{
  "name": "my-app",
  "scopes": ["projects:read", "jobs:write", "results:read"],
  "mode": "external"
}
```

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `name` | string | 否 | 客户端名称 |
| `scopes` | string[] | 否 | 请求的权限列表 |
| `mode` | string | 否 | `external`（返回 token）或 `browser`（设置 cookie） |

**响应**：
```json
{
  "pairing_code": "3CgYva2iwrYyVVZeVIf-aFHlAUs_NxLq",
  "expires_at": "2026-08-13T06:35:53"
}
```

**约束**：
- 配对码 5 分钟过期
- 单次使用
- 失败 5 次后锁定
- 首个客户端只能从 loopback（localhost）创建

#### `POST /clients/pair`

用配对码换取 token。

**请求**：
```json
{
  "pairing_code": "3CgYva2iwrYyVVZeVIf-aFHlAUs_NxLq"
}
```

**响应**（仅 `external` 模式）：
```json
{
  "token": "your-bearer-token-here",
  "client_id": "client_abc123",
  "scopes": ["admin"]
}
```

> **安全**: Token 仅在配对成功时显示一次，服务端只存储 SHA-256 哈希。

#### `GET /clients`

列出所有客户端（需要 admin scope）。

#### `DELETE /clients/{client_id}`

撤销客户端（撤销后 token 立即失效）。

---

### 项目

#### `POST /projects`

创建项目。

**请求**：
```json
{
  "name": "我的小说",
  "description": "可选描述"
}
```

**响应** (201)：
```json
{
  "id": "proj_abc123",
  "name": "我的小说",
  "description": "",
  "external_ref": null,
  "revision": 0,
  "archived_at": null,
  "created_at": "2026-08-13T06:00:00",
  "updated_at": "2026-08-13T06:00:00"
}
```

#### `GET /projects`

列出项目（自动排除已归档项目）。

**查询参数**：
| 参数 | 类型 | 说明 |
|------|------|------|
| `limit` | int | 每页数量，默认 50，最大 500 |
| `cursor` | string | 分页游标 |

#### `GET /projects/{project_id}`

获取项目详情。

#### `PATCH /projects/{project_id}`

更新项目（需要携带当前 `revision` 实现乐观锁）。

**请求**：
```json
{
  "name": "新名字",
  "description": "新描述",
  "revision": 0
}
```

成功后 `revision` 自动 +1。`revision` 不匹配返回 409。

#### `DELETE /projects/{project_id}`

软归档项目（不物理删除）。归档后项目不出现在列表中，不能提交新任务。

---

### 来源与正文

#### `POST /sources`

创建来源文档。

**请求**：
```json
{
  "project_id": "proj_abc123",
  "name": "正文"
}
```

#### `GET /sources`

列出来源。

**查询参数**：
| 参数 | 类型 | 说明 |
|------|------|------|
| `project_id` | string | 按项目过滤 |

#### `POST /sources/{source_id}/versions`

上传正文版本（不可变，相同内容自动去重）。

**请求**：
```json
{
  "text": "第一章 张三出门...\n\n第二章 遇见李四..."
}
```

**响应**：
```json
{
  "id": "ver_abc123",
  "source_id": "src_xyz",
  "version_number": 1,
  "content_hash": "sha256...",
  "char_count": 1234,
  "deduplicated": false
}
```

**特性**：
- CRLF 自动规范化为 `\n`
- 相同内容哈希返回已有版本（`deduplicated: true`）
- 最大 20 MiB（可通过 `STORYMAP_MAX_SOURCE_BYTES` 配置）

#### `GET /sources/{source_id}/versions`

列出版本。

#### `GET /sources/{source_id}/versions/{version_id}`

获取版本详情。

#### `GET /sources/{source_id}/versions/{version_id}/content`

获取版本正文内容。

#### `POST /sources/{source_id}/versions/{version_id}/chapter-detection`

触发章节检测（同步执行）。

**请求**（body 必填）：
```json
{
  "detector_version": "v1"
}
```

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `detector_version` | string | 否 | 章节检测器版本，默认 `"v1"` |

**响应** (200)：
```json
{
  "boundary_set_id": "cbs_xxx",
  "source_version_id": "ver_xxx",
  "detector_version": "v1",
  "boundaries": [
    {"ordinal": 0, "title": "第一章", "start_offset": 0, "end_offset": 1234, "confidence": 1.0, "detector": "v1"}
  ],
  "cached": false
}
```

> **关键**：body 必填（即使只传默认 `detector_version`），不传 body 会 422。

#### `GET /sources/{source_id}/versions/{version_id}/boundaries`

获取章节边界（最近一次检测结果）。

---

### 分析任务

#### `POST /analysis-jobs?project_id={project_id}`

提交分析任务。

**请求**：
```json
{
  "source_version_ids": ["ver_abc123"],
  "profile": "default",
  "model_id": "optional-model-id",
  "options": {
    "chunk_size": 2000,
    "concurrency": 4
  },
  "external_ref": "your-internal-id",
  "prompt_version": "v1"
}
```

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `source_version_ids` | string[] | **是** | 要分析的所有正文版本 ID（按顺序一一对应 worker 的 chunk）；空数组 = 使用项目当前最新 source version |
| `profile` | string | 否 | 分析配置，默认 `"default"` |
| `model_id` | string | 否 | 指定模型 ID；省略则用默认模型；无默认则 409 `MODEL_NOT_CONFIGURED` |
| `options` | object | 否 | 分析选项（chunk_size / concurrency 等） |
| `external_ref` | string | 否 | 你的内部唯一 ID（用于幂等去重） |
| `prompt_version` | string | 否 | 提示词版本，默认 `"v1"` |

**响应** (201)：
```json
{
  "id": "job_abc123",
  "source_version_ids": ["ver_abc123"],
  "profile": "default",
  "model_id": "llm_xxx",
  "status": "queued",
  "total_chunks": 1,
  "result_set_id": null,
  "worker_id": null,
  "lease_expires_at": null,
  "created_at": "2026-08-13T07:00:00",
  "updated_at": "2026-08-13T07:00:00"
}
```

> **关键**：必须带 `source_version_ids`，否则 422 `invalid_payload`。worker 按顺序消费每个 source version（chunk 0 = 第一个 source version，chunk 1 = 第二个，依此类推）。
  "total_chunks": 10,
  "completed_chunks": 0,
  "created_at": "2026-08-13T06:00:00"
}
```

**状态机**：
```
queued → running → succeeded
                 → partial
                 → failed
                 → cancelled
running → pausing → paused → queued
```

#### `GET /analysis-jobs`

列出项目的任务。

#### `GET /analysis-jobs/{job_id}`

获取任务详情（含进度）。

**响应**：
```json
{
  "id": "job_abc123",
  "status": "running",
  "total_chunks": 10,
  "completed_chunks": 7,
  "error_message": "",
  "result_set_id": null
}
```

#### `GET /analysis-jobs/{job_id}/result`

获取任务结果（任务成功后可用）。

#### `POST /analysis-jobs/{job_id}/pause`

暂停任务。

#### `POST /analysis-jobs/{job_id}/resume`

恢复任务。

#### `POST /analysis-jobs/{job_id}/cancel`

取消任务。

#### `POST /analysis-jobs/{job_id}/retry`

重试失败任务（复用同一任务行，只重跑失败切片）。

---

### 结果集

#### `GET /result-sets?project_id={project_id}`

列出项目的所有结果集。

#### `GET /result-sets/{result_set_id}`

获取结果集详情。

#### `GET /result-sets/{result_set_id}/entities`

分页读取实体。

**查询参数**：
| 参数 | 类型 | 说明 |
|------|------|------|
| `limit` | int | 每页数量，默认 50，最大 500 |
| `cursor` | string | 分页游标 |
| `type` | string | 按实体类型过滤 |

**响应**：
```json
{
  "items": [
    {
      "entity_key": "person_zhangsan",
      "name": "张三",
      "type": "person",
      "sect": "",
      "first_chapter": "第一章",
      "confidence": 0.95,
      "evidence_level": "exact"
    }
  ],
  "next_cursor": "eyJ...",
  "has_more": true
}
```

#### `GET /result-sets/{result_set_id}/relationships`

分页读取关系。

**响应**：
```json
{
  "items": [
    {
      "relationship_key": "rel_abc123",
      "source_key": "person_zhangsan",
      "target_key": "person_lisi",
      "raw_label": "师父",
      "normalized_type": "mentor",
      "direction": "source_to_target",
      "confidence": 0.91,
      "evidence_level": "exact",
      "occurrence_count": 3
    }
  ],
  "next_cursor": "eyJ...",
  "has_more": false
}
```

#### `GET /result-sets/{result_set_id}/evidence`

分页读取证据。

**证据粒度**：
- `exact` — 精确到段落偏移
- `chapter_only` — 仅知道章节
- `inferred` — 推断得出

#### `GET /result-sets/{result_set_id}/graph`

获取完整图谱（实体 + 关系）。默认最多 20,000 条关系，超过返回 422 `GRAPH_TOO_LARGE`。

---

### 别名

#### `GET /projects/{project_id}/aliases`

列出别名规则。

#### `POST /projects/{project_id}/aliases`

创建别名。

**请求**：
```json
{
  "alias_label": "韩老魔",
  "canonical_label": "韩立"
}
```

#### `DELETE /projects/{project_id}/aliases/{alias_id}`

删除别名（归档）。

---

### 事件流

#### `GET /events`

分页查询事件日志。

**查询参数**：
| 参数 | 类型 | 说明 |
|------|------|------|
| `project_id` | string | 按项目过滤 |
| `after` | string | 游标，只返回更新的事件 |
| `limit` | int | 每页数量 |

#### `GET /events/stream`

SSE 实时事件流。

```javascript
const es = new EventSource('/api/v1/events/stream?project_id=proj_abc');
es.addEventListener('job.progress', (e) => {
  const data = JSON.parse(e.data);
  console.log(`Progress: ${data.completed}/${data.total}`);
});
es.addEventListener('result_set.published', (e) => {
  console.log('Result ready!', JSON.parse(e.data));
});
```

**事件类型**：
- `job.created` — 任务创建
- `job.started` — 任务开始
- `job.progress` — 进度更新
- `job.completed` — 任务完成
- `job.failed` — 任务失败
- `result_set.published` — 结果发布

**断线重连**：携带 `Last-Event-ID` Header 重连，只接收新事件。

---

### 模型管理

#### `GET /models`

列出已配置的模型。

#### `POST /models`

添加模型配置。

#### `PATCH /models/{model_id}`

更新模型配置。

#### `DELETE /models/{model_id}`

归档模型（不影响正在使用该模型的任务）。

#### `POST /models/{model_id}:test`

测试模型连通性（15 秒超时）。

---

### 上传与传输

#### `POST /uploads`

创建分块上传会话。

#### `PATCH /uploads/{upload_id}`

追加上传块（使用 `Upload-Offset` Header）。

#### `POST /uploads/{upload_id}/complete`

完成上传（校验字节数和 SHA-256）。

#### `POST /export-jobs`

导出项目数据。

#### `POST /import-jobs`

导入项目数据。

---

### 维护作业

#### `POST /backup-jobs`

创建备份。

#### `POST /restore-jobs`

恢复备份（仅 admin，执行前停止所有任务）。

#### `POST /maintenance-jobs`

创建维护作业（purge 等）。

---

## 错误处理

### HTTP 状态码

| 状态码 | 说明 |
|--------|------|
| 200 | 成功 |
| 201 | 创建成功 |
| 400 | 请求格式错误 |
| 401 | 未认证（缺少或无效 token） |
| 403 | 权限不足（scope 不够） |
| 404 | 资源不存在 |
| 409 | 冲突（revision 不匹配、幂等键冲突、状态转换非法） |
| 410 | 资源已归档 |
| 422 | 请求语义错误（图谱过大等） |
| 429 | 请求过多（返回 `Retry-After` Header） |
| 500 | 服务端内部错误 |
| 503 | 服务不可用（维护模式） |

### 错误码

| Code | 说明 |
|------|------|
| `VALIDATION_ERROR` / `invalid_payload` | 请求参数校验失败（422） |
| `NOT_FOUND` / `project_not_found` | 资源不存在（404） |
| `CONFLICT` | 状态冲突 |
| `IDEMPOTENCY_CONFLICT` | 幂等键冲突（同键不同请求体，409） |
| `INVALID_JOB_TRANSITION` | 非法任务状态转换（409） |
| `GRAPH_TOO_LARGE` | 图谱超过 20,000 条关系（422） |
| `MODEL_NOT_CONFIGURED` | 任务未指定 model_id 且无默认模型（409） |
| `LEGACY_TASK_ACTIVE` | 旧任务仍在运行（兼容期） |
| `INSUFFICIENT_SCOPE` | 权限不足（403） |
| `missing_token` | 未携带 Authorization Header（401，鉴权启用时） |
| `invalid_token` | token 无效或已撤销（401） |
| `invalid_scope` | 请求的 scope 不在白名单（422） |
| `rate_limited` | 配对码请求频率超限（429） |
| `models_unavailable` | 模型读取失败（500，加密列不一致等） |

> **注意**：当前版本未强制鉴权，所有端点可直连。鉴权启用后错误码如上。

## 分页

所有集合端点统一使用 cursor 分页。

**请求**：
```
GET /api/v1/result-sets/{id}/entities?limit=50&cursor=eyJ...
```

**响应**：
```json
{
  "items": [...],
  "next_cursor": "eyJpZCI6...",
  "has_more": true
}
```

- `limit`: 默认 50，最大 500
- `cursor`: 不透明字符串，不要解析或构造
- `has_more`: 是否还有更多数据
- `next_cursor`: 下一页游标（`has_more=false` 时为 null）

---

## 幂等写入

所有写入端点支持 `Idempotency-Key` Header。

```
POST /api/v1/projects
Idempotency-Key: my-unique-key-123
Content-Type: application/json

{"name": "我的项目"}
```

**行为**：
- 同一 `Idempotency-Key` + 相同请求体 → 返回缓存响应（不重复执行）
- 同一 `Idempotency-Key` + 不同请求体 → 返回 409 `IDEMPOTENCY_CONFLICT`
- 不同 `Idempotency-Key` → 正常执行

**适用场景**：
- 网络重试时避免重复创建
- 分布式系统中的 exactly-once 语义

---

## SDK 生成

使用 OpenAPI Spec 自动生成客户端：

```bash
# 下载 spec
curl http://your-server:28000/api/v1/openapi.json > openapi.json

# Python
pip install openapi-python-client
openapi-python-client generate --path openapi.json

# TypeScript
npx openapi-typescript openapi.json -o api.d.ts
# 或
npx openapi-generator-cli generate -i openapi.json -g typescript-fetch -o ./api

# Go
go install github.com/deepmap/oapi-codegen/cmd/oapi-codegen@latest
oapi-codegen -package api openapi.json > api.go

# Java (Spring Boot)
openapi-generator generate -i openapi.json -g spring -o ./api-java

# Rust
cargo install openapi-generator-cli
openapi-generator generate -i openapi.json -g rust -o ./api-rs

# C# (.NET)
openapi-generator generate -i openapi.json -g csharp -o ./api-cs
```

---

## FAQ

### Q: 如何在生产环境部署？

```bash
# 设置环境变量
export STORYMAP_DB=/data/storymap.db
export STORYMAP_CORS_ORIGINS=https://your-app.com
export STORYMAP_AUTH_MODE=enabled

# 启动
python backend/main.py --host 0.0.0.0 --port 28000
```

### Q: 如何让旧 API 和新 v1 API 共存？

旧 `/api/*` 路由保持兼容，新客户端应使用 `/api/v1/*`。旧路由响应中会包含 `Deprecation` Header。

### Q: Token 丢了怎么办？

通过 `/api/v1/clients/pairing-codes` 创建新的配对码，用新 token 替换。旧 token 可通过 `/api/v1/clients/{id}` 撤销。

### Q: 支持哪些 LLM？

通过 `/api/v1/models` 管理，支持所有 OpenAI 兼容接口：DeepSeek、Moonshot、智谱、通义、火山、百炼、OpenRouter、vLLM、Ollama、LM Studio 等。

### Q: 数据安全？

- Token: 仅存 SHA-256 哈希，明文只在配对时返回一次
- 模型密钥: AES-256-GCM 加密存储
- 传输: 生产环境建议 TLS 反向代理
- 配对码: HMAC-SHA256 签名，服务重启自动失效

### Q: 如何设置默认模型？

任务提交时不传 `model_id` 必须有默认模型，否则 409 `MODEL_NOT_CONFIGURED`。

```bash
# 方法一：通过 v1 API
curl -X PATCH http://localhost:28000/api/v1/models/llm_xxx \
  -H 'Content-Type: application/json' \
  -d '{"is_default": true}'

# 方法二：直接更新数据库
sqlite3 storymap.db "UPDATE llm_models SET is_default=1 WHERE id='llm_xxx';"
```

### Q: 如何启动底座？DB 路径在哪？

**必须从仓库根目录启动**，DB 默认在 `<repo>/storymap.db`。

```bash
cd /path/to/ai-novel-screenplay-analyzer   # 仓库根目录
python backend/main.py                     # 启动后端
```

如果从 `backend/` 目录启动，DB 会跑到 `backend/storymap.db`（空库陷阱，启动时显示 `Task 12: added projects.archived_at` 但表都为空）。可通过环境变量显式指定：

```bash
export STORYMAP_DB=/absolute/path/to/storymap.db
python backend/main.py
```

Windows 一键启动脚本 `start.cmd` 已正确处理此路径。

### Q: v1 worker 自动启动吗？

是。`main.py` 启动时会自动拉起 v1 job consumer 守护线程（`STORYMAP_DISABLE_WORKER=1` 可禁用）。Worker 持续轮询 `analysis_jobs` 表的 `queued` 状态，按 `created_at` 顺序消费。

### Q: 性能限制？

- 正文上传: 最大 20 MiB（可配置）
- 分页: 最大 500 条/页
- 图谱: 最大 20,000 条关系（超过需分页）
- 并发: 可配置 LLM 并发数（默认 8）

---

## 联系

- 仓库: https://github.com/ops120/ai-novel-screenplay-analyzer
- Issues: https://github.com/ops120/ai-novel-screenplay-analyzer/issues
- OpenAPI Spec: `GET /api/v1/openapi.json`
