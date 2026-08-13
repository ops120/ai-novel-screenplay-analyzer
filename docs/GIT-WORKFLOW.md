# Git 推送规范（通用版）

> 适用：单机 → 小团队 → 多 agent 并行的渐进式场景
> 目标：**推送可逆、内容可追、密钥可救**

## 0. 默认安全策略

```bash
git config --global push.default nothing
```

**含义**：所有 `git push`（不带参数）会**拒绝执行**，必须显式写明 refspec 才推送：

```bash
# ❌ 这个现在什么都不做（防止误推）
git push

# ✅ 必须显式指定
git push origin feat/clients
git push origin main
git push origin HEAD:feat/clients
```

**为什么**：默认不推，逼你在每次推送前明确意图，避免误推敏感数据到远端。

**单次覆盖**：临时想用默认行为时，加 `--no-verify` 或显式 refspec 即可。

> 本仓库已全局启用此规则。新机器 clone 后第一时间执行：

## 1. 分支模型

```
main                    ← 唯一长期分支，所有 release 都在这里
  ├── feat/<scope>-<n>  ← 功能分支
  ├── fix/<scope>-<n>   ← 修复分支
  ├── chore/<scope>-<n> ← 重构/文档/杂事
  └── agent/<id>-<n>    ← agent/worker 任务产物
```

| 分支前缀 | 用途 | 示例 |
|---|---|---|
| `feat/` | 新功能 | `feat/v1-api-clients` |
| `fix/` | 修复 bug | `fix/openapi-prefix-mismatch` |
| `chore/` | 重构/文档/依赖 | `chore/gitignore-cleanup` |
| `refactor/` | 重构不改变行为 | `refactor/extract-analysis-core` |
| `perf/` | 性能优化 | `perf/cache-event-log` |
| `test/` | 仅添加测试 | `test/v1-contract-coverage` |
| `agent/` | Agent/worker 任务 | `agent/wf_2495f438-aa5-3` |

---

## 2. Commit 规范

### 2.1 格式

```
<type>(<scope>): <subject>           ← 50 字以内，祈使句，不大写结尾，不加句号
                                       （可选正文：72 字/行 wrap）
                                       （可选 footer: BREAKING CHANGE / Closes #N）
```

**type** 必须用：
- `feat` — 新功能
- `fix` — bug 修复
- `refactor` — 既非 feat 也非 fix
- `perf` — 性能
- `test` — 测试
- `chore` — 工具/依赖/杂事
- `docs` — 仅文档
- `style` — 格式（不改逻辑）
- `revert` — 回滚

**scope** 是模块名（`backend`、`frontend`、`api_v1`、`capabilities`、`docs` 等），可选但强烈推荐。

### 2.2 实战范例

```bash
# ✅ 好
feat(api_v1): add client pairing with HMAC pair codes
fix(platform_service): align source_versions schema with repository
chore(gitignore): prevent db backup variants from being tracked
docs: add third-party API integration guide

# ❌ 差
update code
fix bug
feat: stuff
WIP
```

### 2.3 多项改动时用 `\n\n`

```bash
git commit -m "feat(api_v1): client pairing + idempotent writes

- token 256-bit random, SHA-256 hash stored only
- HMAC-SHA256 pairing code (key not persisted)
- Idempotency-Key header supported on write endpoints
- scope-based authz (projects:read, jobs:write, ...)
- bootstrap: first pair code from loopback only

Closes #42"
```

---

## 3. 推送策略

### 3.1 日常推送（推荐）

```bash
# 1. 工作树干净 + 拉到最新
git fetch origin && git rebase origin/main

# 2. 改完一个原子单位 → 即时 commit
git add <specific_files>          # 永远不要 git add .
git commit -m "fix(api_v1): align capabilities feature flags"

# 3. 推送
git push origin feat/<branch>
```

**核心：每个 commit 必须可独立 revert / cherry-pick**。

### 3.2 Agent/Worker 批量产物

Agent 一次性产出多个 commit 时，**每个 commit 必须独立可读**：

```bash
# 推送顺序：先全部本地分支 → 逐个 PR / merge → 推 main
for wt in agent/wf_*; do
  git merge --no-ff $wt -m "merge: $wt"
done
git push origin main
```

**merge commit message 必须列出本次合并的所有任务**：
```
merge: agent/wf_xxx-{1,2,3,4,5} — v1 API endpoints
- Task 4: protocol + health + capabilities
- Task 5: client pairing + idempotency
- Task 6: project CRUD with soft archive
- Task 13: persistent events + SSE
- Task 15: upload/import/export/backup
```

### 3.3 推送前自检清单

```bash
# 1. 不要泄露敏感信息
git diff origin/main..HEAD | grep -iE "sk-[a-z0-9]{10,}|api[_-]?key.*['\"][^'\"]{16,}|password.*=" | head
git status --short | grep -iE "\.env$|\.pem$|storymap\.db$|.*\.bak$" | head

# 2. 测试通过
python -m pytest backend --tb=no -q | tail -1
npm test --workspace frontend | tail -3

# 3. 构建通过
npm run build --workspace frontend 2>&1 | tail -1

# 4. 提交信息合规
git log origin/main..HEAD --format="%s" | head
```

---

## 4. 紧急回滚

### 4.1 普通 commit 回滚

```bash
# 撤销最后一个 commit（保留改动）
git reset --soft HEAD~1

# 撤销并丢弃改动（彻底回滚）
git reset --hard HEAD~1

# 撤销已推送的 commit（生成反向 commit）
git revert <sha>
git push origin main
```

### 4.2 密钥泄漏（严重事故）

```bash
# 1. 立即从服务商控制台作废密钥
# 2. 从所有历史中清除
git filter-repo --invert-paths --path <leaked_file>
# 3. 强制推送（警告：这会重写历史，所有协作者需重 clone）
git push origin main --force

# 4. 提交 GitHub Support 申请从 fork 中清除
# https://support.github.com/contact/reported-content
```

---

## 5. 工作树卫生（多任务并行必备）

### 5.1 隔离

每个 agent/任务用独立 worktree，避免文件锁冲突：

```bash
git worktree add ../project-feat-clients -b feat/clients main
cd ../project-feat-clients && <do work>
git worktree add ../project-fix-capabilities -b fix/capabilities main
```

### 5.2 合并冲突时

```bash
# 触发冲突：merge 后看到 "CONFLICT"
git status | grep "both modified"

# 选项 1：接受对方（适合 schema/配置类）
git checkout --theirs <file>
git add <file>

# 选项 2：保留双方（适合测试/无关文件）
git checkout --theirs <file>
git add <file>

# 选项 3：合并冲突（适合真正冲突的代码）
# 手动打开文件解决 <<<<<<< HEAD 和 >>>>>>> 标记

# 收尾
git commit --no-edit
```

### 5.3 删除 worktree

```bash
git worktree remove <path> --force
```

---

## 6. .gitignore 必备项

```gitignore
# 敏感
.env
.env.*
*.pem
*.key
secrets/

# 数据库
*.db
*.db.*
*.sqlite*
storymap.db*

# 备份
*.bak
*.backup
backups/

# 大文件（用 git-lfs 或直接不放）
*.zip
*.tar.gz

# 临时
*.tmp
*.log
.pytest_cache/
.playwright-mcp/

# 系统
.DS_Store
Thumbs.db

# 编辑器
.vscode/
.idea/
*.swp
```

---

## 7. 常见错误 & 正确做法

| 错误做法 | 正确做法 |
|---|---|
| `git add .` / `git add -A` | `git add <specific_files>`（防误加 .env、db 等） |
| `git commit -m "update"` | `fix(api_v1): handle null source_version_ids` |
| `git push --force` 直接用 | 除非清理敏感数据，否则用 `git push --force-with-lease` |
| commit 含 `storymap.db.bak` / `.env` | 用 `git rm --cached <file>` + 加 .gitignore |
| 多项无关改动放在一个 commit | 每个原子改动单独 commit |
| 不写 commit body | 复杂改动必须写 body 解释 why |
| 直连 origin/main 工作 | 用功能分支 → PR/MR → 合并 |
| 把数据库文件加进版本库 | 永远不，用备份工具或迁移脚本 |
| 在 commit 里写敏感信息 | 用环境变量、keyring、加密存储 |

---

## 8. 紧急清单（出事故时 5 分钟内做完）

```bash
# 1. 停手（避免新 commit 把敏感信息再扩散）
git status --short

# 2. 评估范围
git log --all --oneline --diff-filter=A -- <leaked_file> | head -5
git grep -l "<secret>" $(git rev-list --all) | head

# 3. 立即去服务商控制台 revoke 密钥（无论是否清历史）

# 4. 从当前分支移除
git rm --cached <file>
echo "<file>" >> .gitignore
git commit -m "chore: remove leaked <file>, add to gitignore"

# 5. 重写历史（如已推送）
git filter-repo --invert-paths --path <file>
git push origin main --force

# 6. 通知 fork 持有者 + GitHub Support

# 7. 写事后总结（postmortem）到 docs/
```

---

## 9. 一页速查卡

```bash
# 日常（默认不推，git push 不带参数无效）
git status
git add <file>
git commit -m "type(scope): subject"
git push origin feat/<branch>      # 必须显式 refspec

# 切换任务
git stash
git checkout -b feat/<new>
git stash pop

# 紧急
git log --oneline -5          # 找坏 commit
git revert <sha>             # 生成反向 commit
git push origin main          # 安全推送

# 密钥泄漏
git rm --cached <file>
git filter-repo --invert-paths --path <file>
git push origin main --force          # 显式 refspec + --force
```

---

> **记住**：每个 commit 都是独立时间胶囊。能 revert、能 cherry-pick、能被 1 行命令撤回——这才叫"可推送"。