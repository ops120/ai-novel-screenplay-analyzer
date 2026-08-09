# 安全实体消歧：方案、计划与进展

更新时间：2026-08-10

开发分支：`codex/entity-resolution-safety`

隔离工作树：本地功能 worktree（文档不记录机器绝对路径）

## 目标

解决长篇文本中本名、道号、别名和称号被拆成多个人物，或仅凭相似线索被错误合并的问题。首个验收案例是“鲁卫英 / 璇玑子”：系统应给出带原文依据的 `45 / pending` 候选，而不是直接认定为同一人。

## 安全边界

1. 消歧操作不改写或删除 raw 人物、关系和原文观察；删除整个项目仍按 FK CASCADE 清理。
2. `canonicalNodeMap` 只表示已确认身份；`provisionalDisplayGroupMap` 只做临时显示折叠。
3. AUTO 只有两条入口：权威原文中的严格同句直接身份，或唯一、活动、稳定类型 verified alias 的精确锚定复用。
4. 门派、外观、共同邻居和叙事距离只生成软证据；分数本身不能授予 AUTO 资格。
5. low score 表示证据不足，不表示确认不同；只有人工拒绝或验证过的 `different_from` 形成 cannot-link。
6. 模型 local ID 只在当前 JSON 响应内有效；持久 ID 由权威文本修订和稳定事实键生成。
7. span 必须逐字匹配无注入前缀的 raw chunk；错误或歧义 span 禁止 provisional grouping、direct AUTO 和 verified-alias AUTO。
8. soft blocker 只能由人工显式覆盖并审计；hard constraint 不能覆盖。alias 冲突阻止 AUTO 和注册别名，但允许 map-only。
9. 接受、拒绝、拆分和撤销都必须版本校验、事务提交和追加审计事件。
10. 外部 LLM 会接收分析文本；本地 SQLite 存储不等于数据不出站。

## 设计概要

处理链路：

1. 模型并行抽取 response-local 人物、关系和可选原文 span。
2. 后端依据权威全文 `text_revision` 校验 span，幂等保存不可变 observation 和 raw graph。
3. 每项目串行、带 owner token 与租约扫描候选；应用结果时校验 scan generation、project generation、text revision 和全文 hash。
4. 严格证据可自动映射；软证据只生成 pending 候选。
5. 人工可选择规范人物、只映射当前 occurrence、注册稳定别名、拒绝、拆分暂聚或撤销决定。
6. 读取时生成 resolved projection，并保留关系方向、章节、stage 和时间线事实。

主要数据层：

- raw node / edge observations；
- verified aliases；
- many-to-one canonical mappings；
- provisional display names / memberships；
- resolution candidates / evidence / cannot-links；
- versioned events、project generation 和 scan lease/state。

## 实施进度

### 已完成并验证

- [x] 创建隔离工作树和功能分支。
- [x] 完成安全策略、数据模型、API 和并发边界设计；任务创建原子性与跨 event-loop 门控仍按下方发布项加固。
- [x] 建立 span、幂等键、投影、候选评分、决策、撤销和扫描的 TDD 基线。
- [x] 实现不可变 raw persistence，并接入 HTTP `/analyze` 与后台 task engine。
- [x] 保留无法映射到权威原文的直接粘贴兼容路径，同时禁用该路径的自动身份映射。
- [x] 实现版本化 accept、reject、map-only、verified alias、soft-blocker override、split 和 undo。
- [x] 实现带租约和 CAS 的候选扫描、legacy backfill、暂聚与 raw/resolved 投影。
- [x] 将旧 `/cleanup` 改为非破坏性候选扫描，保留兼容响应字段且 raw 删除计数为 0。
- [x] 实现实体消歧 HTTP 路由和结构化 404/409/422 错误。
- [x] 实现备份 schema v2 的明文及稳定本机身份下的 Fernet 往返、ID 重映射、v1 兼容和事务回滚。
- [x] 完成备份 v2 独立审查。
- [x] 更新 PRD，使功能状态、安全边界、任务 API、评分、备份、隐私和当前验证快照与实现一致。

### 前端接线与浏览器验证已完成

- [x] 前端实体消歧 API 封装、store 状态和复核抽屉组件已经存在。
- [x] `App.jsx` 已接入“疑似人物 N”入口和 `EntityResolutionReviewDrawer`。
- [x] App、抽屉、store 与后端使用正式字段契约，包括 `expected_version`、canonical 选择、`provisionalRawMembers / provisionalRawNodeIds`、summary 和 409 刷新。
- [x] pending badge、ESC/focus、关闭后焦点返回和状态保持图刷新完成验证。
- [x] 前端全量测试 280/280 通过，Vite production build 通过。
- [x] 真实浏览器冒烟确认未选项目按钮禁用；选择 `op` 后入口显示 2546；抽屉可打开/关闭且焦点返回；最终 reload 无新增 console error。

### 发布与后续加固状态

- [ ] 为同项目并发创建任务增加原子唯一约束，并验证并发 POST 只能产生一个活动任务；当前仅验证顺序请求的第二个返回 409。
- [ ] 加固跨 event-loop / 多进程的全局 LLM 并发门控，或把单进程单 event-loop 固化为部署约束并完成验证。
- [x] 通过显式白名单排除 `_patch*.py`、`_probe*.py`、临时启动脚本、真实数据导出和数据库伴随文件，只提交预期交付物。
- [x] 完成最终规格与代码质量独立审查，Critical / Important / Minor 均为 0。
- [x] 提交并推送功能分支至 `origin/codex/entity-resolution-safety`。
- [ ] 是否合入 `main` 和切换标准端口由用户另行决定。

## 当前验证快照

截至 2026-08-10 最终代码与浏览器冒烟快照：

- 后端 `unittest discover`：185/185 通过。
- 备份 v2 专项：18/18 通过；独立审查未发现剩余 Critical/Important 问题。
- 前端全量测试：280/280 通过。
- Vite production build：通过。
- `git diff --check`：通过。
- 浏览器冒烟：未选项目时入口禁用；选择 `op` 后 pending badge 为 2546；抽屉开关和焦点返回正常；最终 reload 无新增 console error。
- 功能分支已推送至 `origin/codex/entity-resolution-safety`，但尚未合入 `main`；标准端口仍不能视为本分支发布版本。

## 关键行为验证

### 鲁卫英 / 璇玑子

- 高频共同人物“韩立”计 0。
- 低度共同邻居“南陇侯”计 15。
- 20,000 字以内叙事连续性计 20。
- 同门派与描述兼容合计 10。
- 总分严格为 `45 / pending`，`auto_eligible=0`，不自动合并。
- 万法门“璇玑”与天极门“鲁卫英 / 璇玑子”不形成该身份候选。
- 同构改名 fixture 得到相同结论，规则未硬编码小说人物。

### 自动映射

- 人工以 `dao_name` 接受并注册“璇玑子”后，后续具有唯一、正确权威 span 的新 occurrence 才能复用该 alias。
- 否定、误认、不确定语气、第三方转述、同句两个同名人物或人物间关系边会阻止 AUTO。
- cannot-link 和关系 blocker 按整个 canonical component 检查。
- alias 冲突不允许 AUTO 或注册 alias，但允许显式 map-only。

### 数据与备份

- raw nodes/edges 在 scan、接受、拒绝、拆分、撤销和 cleanup 前后保持不变。
- resolved 图保留有向边、章节、stage 和时间线事实。
- schema v2 保存 project text、raw 图、observations、evidence、provisional 数据、aliases、mappings、candidates、events、cannot-links、state、scans 和 legacy backfills。
- 同一备份可重复导入，每次创建独立项目并安全重映射 ID；该行为不称为幂等。
- Fernet 密文由 hostname 与 machine-id 组合派生密钥；只有 hostname 不变且 machine-id 稳定时才承诺往返，无法取得稳定 machine-id 时不保证后续解密。跨机迁移使用显式明文并按敏感文件保护。

## 性能与真实数据记录

- `op` 项目实体消歧扫描曾因缺少 `(project_id, raw_node_id)` 索引产生全表扫描；加入 `idx_entity_node_obs_project_raw` 后，约 796 万字样本在当前机器实测约 77 秒。
- `ensure_resolution_state` 已修复 legacy 非 autocommit 连接下写入随连接关闭回滚的问题。
- 实测候选中“鲁卫英 ↔ 璇玑子”为 `45 / pending`，自动接受项来自严格同句身份句式。
- 77 秒是当前机器和该数据快照的实测记录，不是跨硬件 SLA。

## 后续执行顺序

1. 按用户指示通过白名单提交并推送功能分支，不合入 `main`。
2. 为同项目并发任务创建增加原子约束，并加固 LLM 跨 event-loop / 多进程门控或固化部署边界。
3. 重新核对发布阻断项；不能因功能测试全绿而跳过并发边界。
4. 发布门槛全部满足后，再由用户决定是否合并与切换标准端口。

## 发布验收清单

- [x] “鲁卫英 / 璇玑子”初始结果严格为 `45 / pending`，不自动合并。
- [x] AUTO 仅来自唯一 verified alias 或严格同句身份证据。
- [x] 朋友、所有格补语、第三方转述、否定和误认不可 AUTO。
- [x] raw nodes/edges 在消歧操作前后保持不变。
- [x] 同一输入重试不增加 occurrence、mapping、candidate、event、version 或 project generation。
- [x] 旧文本修订候选不可在新修订中接受。
- [x] 暂聚只影响显示；接受一个 occurrence 不确认整组。
- [x] 关系投影保留方向、章节、stage 和时间线事实。
- [x] v1/v2 导入、稳定 hostname + machine-id 下的加密往返、重复独立导入和失败回滚通过。
- [x] 复核抽屉完成 App 接线并通过正式 `provisionalRawMembers / provisionalRawNodeIds` 字段契约测试。
- [x] pending badge、ESC/focus、状态保持图刷新和关闭后焦点返回通过验证。
- [ ] 同项目并发 POST 具备原子单活动任务保证。
- [ ] 跨 event-loop / 多进程的 LLM 全局并发门控完成加固验证，或部署边界明确限制为单进程单 event-loop。
- [x] 前端全量测试 280/280、最终 Vite build 和 `git diff --check` 通过。
- [x] 浏览器冒烟确认未选项目禁用、`op` 显示 2546、抽屉开关与焦点返回，reload 无新增 console error。
- [x] 最终代码快照的后端 185/185、前端 280/280、Vite build 和 `git diff --check` 完成。
- [x] 提交范围白名单审计和最终独立审查完成。
- [x] 功能分支已提交并推送至 `origin/codex/entity-resolution-safety`。
- [ ] 是否合并继续等待用户决定。

## 当前结论

后端安全实体消歧、备份 v2 和前端复核链路已通过当前代码快照、浏览器冒烟和最终独立审查；提交范围也已完成白名单审计，功能分支已推送至 `origin/codex/entity-resolution-safety`。任务创建原子性与跨 event-loop / 多进程并发门控仍是发布阻断项，因此该分支不能称为已发布、全部完成或可直接合入 `main`。
