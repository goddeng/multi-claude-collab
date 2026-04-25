# CLAUDE.md — Codebase 指南

> 给在这个仓库做开发的 Claude session 看。包含架构、常用任务、注意事项。

## 🛡️ 安全原则（最高优先级，先读这一节）

**永远不把敏感数据写进 git，不论仓库是否私有。**

### 核心理念

- **可见性是 deployment 决策，敏感性是 content 决策** — 两者绝不能耦合
- **Git 历史不可变** — 一次 commit，永远存在；改可见性 = 历史全部对外暴露
- **私有仓不等于永久安全** — 用户随时改公开 / 协作者扩展 / 账号被盗 / 误操作 → 任何一种都会让"私有"假设失效
- **Defense in depth** — 不能依赖任何单一保护层（"反正是私有的"是危险信号）

### 必须 .gitignore 的内容（不论仓库可见性）

| 类别 | 例 |
|---|---|
| 业务数据 | `projects.json` `tasks.json` `audit.jsonl` `members.json` 等含真实团队/成员/任务/项目的文件 |
| 用户特定配置 | `iterm-profiles.conf`（含真实 Profile 名）/ `.whoami` / `.env` |
| 密钥 / Token | `*.key` `*.pem` `secrets.json` `credentials.json` `.env*` |
| 运行态 | `*.pid` `*.log` `__pycache__` `.running.json` |
| 自动生成的中间产物 | `manager/teams/*.md` `workspaces/*` 等 |

### 代码 / 文档里的占位符约定

涉及示例的地方一律用通用名，**绝不**用真实业务标识符：

- 团队名 → `Team Alpha` / `Team Beta`
- 成员 ID → `alice` / `bob` / `carol` / `dave`
- 项目路径 → `/Users/YOU/Object/your-project`
- URL → `https://example.com`
- ID → `t-example-001` / `TASK-EXAMPLE-001`

### 当用户说"放私有仓里就行" / "我自己看的没事"时

**主动提醒以下风险后再操作**：

1. 你今天的"私有"，是明天可能"公开"的（visibility 是个开关，可以单击切换）
2. Git 历史不可变 — commit 进去就洗不掉，除非删库 / force-push / git-filter-repo（都很贵）
3. 协作者扩展、账号泄露、第三方工具集成都会扩大暴露面
4. 同样的内容写在 .gitignore 文件里，对你的工作流没有任何成本，但锁住了未来的风险

如果用户坚持仍要放，**至少把可执行的密钥/token 留在外面**，业务名可以容忍。

### 检查清单（每次 commit 前自查）

```bash
# 扫敏感关键词（项目特定的可加到 .gitleaks-custom.toml）
git diff --cached | grep -E "<你公司名>|<项目代号>|<真实成员 ID>|<真实路径>|sk-|tk-|api_key=|password=" && \
  echo "🚨 别 commit！" || echo "✅ 干净"
# 把 <...> 占位符替换为你项目真实需要拦截的关键词；
# 也建议用 .gitleaks-custom.toml 把它们写成正式规则

# 看 .gitignore 是否覆盖了新增的运行态文件
git status --ignored
```

### 历史教训（2026-04 收购）

我（这个 session 的 Claude）曾在用户说"先做私有仓"时，把含有真实业务名（公司名 / 成员 ID / 路径）的文件直接 commit 进去。后来用户问"改公开了别人能从历史找回吗"，
触发了 **删库重建 + force-push + 重新 commit** 的紧急修复。该事故的根因：把"私有"当成了内容安全的保险丝。

**永远不要重复这个错误。**

## 项目定位

`multi-claude-collab`：让多个本地 Claude Code 会话扮演**一个团队的不同成员**协作。
所有交互通过本机 iTerm2 + AppleScript 完成，**不依赖任何云服务**。

未来的远程协作能力在独立项目 `collab-cloud` 里实现，本仓库保持单机自治。

## 架构速览

```
manager/server.py        # Flask 入口 + 全部路由（~1700 行，模块化中）
manager/session_mgr.py   # iTerm2 会话管理（启停 / write_to_session）
manager/index.html       # UI 入口
manager/static/app.js    # 前端 SPA（无框架，~900 行）
manager/static/style.css

scripts/team.sh          # 成员协作主脚本（在 Claude 终端里被调用）
scripts/open-team.sh     # 一键打开整个团队（iTerm2 多 Tab）
scripts/collab-manager.sh

workspaces/<pid>/        # 每个项目独立的 inbox/tasks/log（运行态）
```

## 关键概念

### 数据模型

- **Project**: 一个团队（含 member_ids / leader_id / system_prompt 等）
- **Member**: 全局成员池（含 role / system_prompt / project_path / launch_command）
- **Task**: 状态机 `todo → in_progress → done` (+ cancelled)
- **Audit**: JSONL 追加日志，记录 Leader 操作

### 三种存储

| 文件 | 内容 | 用途 |
|---|---|---|
| `manager/projects.json` | 项目 + 成员池 | 配置真相源 |
| `manager/tasks.json` | 所有任务 | 任务真相源（API 优先）|
| `manager/audit.jsonl` | 审计事件 | 追加式，不可改 |
| `workspaces/<pid>/tasks/active/<id>.md` | 人可读的任务时间线 | 由 server.py 同步生成 |
| `workspaces/<pid>/inbox/<mid>.md` | 离线消息兜底 | write_to_session 失败时用 |

### Transport 抽象（当前简单版）

`session_mgr.write_to_session(member_id, text, submit=False)`:
- `submit=True` → 文本 + 0.15s 延迟 + 第二个空回车（强制 Claude 提交长消息）
- `submit=False` → 单次 write text（适合 /exit、/loop 等短 slash 命令）

任务通知用 `submit=True`，slash 命令用 `submit=False`。

### Leader 权限

- 项目有 `leader_id` 字段
- API 收到带 `actor` 的 PATCH 请求时校验 actor == leader_id
- 没 actor 字段 = Manager UI 直接调，绕过校验（admin 模式）
- 详见 `_require_leader_if_actor` in server.py

### 实时消息注入

`_push_to_member(project_id, member_id, msg)`:
1. 单行化（`\n` → 空格）
2. 在线 → `write_to_session(submit=True)`
3. 离线 → 写入 `workspaces/<pid>/inbox/<mid>.md` + 桌面通知

## 常见开发任务

### 新增 API endpoint
1. 在 `server.py` 找合适的位置加 `@app.post(...)` 路由
2. 如需 Leader 权限：`_require_leader_if_actor(body, proj, "动作描述")`
3. 修改持久化：用 `_load()` / `_save_with_sync()` 配套 `fcntl` 锁
4. 改了状态 → `_audit_log(actor, action, target, before, after)`

### 新增 team.sh 子命令
1. 在 `scripts/team.sh` 顶层 `case "$1"` 加 dispatcher
2. 用 `_need_api` 检查 Manager 可达
3. **传 JSON 给 API 时用 env var + python3** 避免 bash 引号地狱：
   ```bash
   local body=$(T_X="$x" python3 -c 'import json,os;print(json.dumps({"x":os.environ["T_X"]}))')
   ```
4. **解析 API 返回的 JSON 用 stdin** 但**不要用** `<<'PY'`（heredoc 会吞 stdin），用 `python3 -c` 一行式

### 修改前端 UI
1. `index.html` 加 DOM
2. `app.js` 加渲染函数 + 事件绑定
3. `style.css` 加样式
4. **测试**：硬刷新浏览器（Cmd+Shift+R）必做

### 重启 Manager
```bash
bash manager/stop.sh && bash manager/start.sh
```
Manager 改完代码必须重启才生效（Flask debug=False）。

## 已知坑

### bash 嵌套引号陷阱
`python3 -c "$(cat <<'PY' ... PY)"` — 当 Python 代码含嵌套单引号 + 逗号时，bash 会**吞掉**部分字符。**用 `python3 <<'PY' ... PY` + 通过 env var 传数据** 替代。

### iTerm2 粘贴缓冲
长消息（100+ 字符）注入终端后，附带的 Enter 会被 Claude 当作"输入中的换行"，不会自动提交。**用 `submit=True` 补一个空 Enter**。

### Dynamic Profiles 优先于 plist
iTerm2 的 Profile 配置如果在 `~/Library/Application Support/iTerm2/DynamicProfiles/*.json`，**重启 iTerm2 时会覆盖** plist 里的修改。改 Profile 优先改 JSON 文件。

### `$(cat ...)` 命令替换在 macOS 上的 vs Linux 行为差异
本项目主要在 macOS 上运行，注意 BSD 工具（`sed`、`date` 等）行为和 GNU 工具不同。

## 模块化重构计划（未做）

`server.py` 已经 1700+ 行，未来要拆：

```
manager/
├── server.py           # 路由注册（瘦）
├── core/
│   ├── data.py        # _load/_save
│   ├── tasks.py
│   ├── audit.py
│   ├── brief.py
│   └── auth.py
├── transports/
│   ├── base.py
│   └── local_iterm.py  # 现 session_mgr 内容
└── routes/
    ├── projects.py
    ├── members.py
    └── tasks.py
```

## 测试

目前**没有**自动化测试（手工 + curl）。重构前应该先补测试。建议：
- pytest + Flask test_client（API 层）
- bats（team.sh shell 脚本）
- Playwright（UI E2E）

## 与 collab-cloud 的边界

- collab 暴露 webhook 钩子（一个环境变量开关，向下兼容）
- collab-cloud 通过 webhook 接事件 + 通过 API 发命令
- collab 不依赖 collab-cloud；collab-cloud 依赖 collab API
