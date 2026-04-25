# 多 Claude 会话协作系统 (multi-claude-collab)

让多个 Claude Code 会话扮演**同一个团队的不同成员**，通过共享的本地协作目录进行任务分派、消息同步、审计追踪 —— 模拟真实团队的协作。

## ✨ 核心能力

- 👥 **成员池 × 项目** — 成员是全局资源，可挂接到多个项目
- 🎯 **三层 System Prompt 注入** — 自动团队简报 + 项目级共识 + 成员个人指令
- 📋 **实时任务协作** — `todo → in_progress → done` 状态机，跨成员实时推送
- 👑 **Leader 权限** — 项目 Leader 可配置成员角色和 system prompt
- 📚 **9 个内置 Prompt 模板** — 前端/后端/DBA/QA/PM/DevOps/风控/Leader 等
- 📜 **审计日志** — 所有 Leader 操作可追溯
- 🔄 **一键重启成员** — 改完 system prompt 立刻应用
- 🖥️ **Manager Web UI** — 看板视图（按状态 / 按成员）+ 任务详情 + 实时刷新

## 🚀 快速开始

### 0) 依赖

- macOS（核心机制依赖 iTerm2 + AppleScript）
- iTerm2 应用
- Python 3.11+
- Flask（`pip install flask`）

### 1) 第一次运行

```bash
git clone <你的私有仓> collab
cd collab

# 拷贝示例配置（首次运行才需要）
cp examples/projects.example.json manager/projects.json
cp examples/members.example.json members.json

# 启动 Manager
bash manager/start.sh
# → 打开 http://127.0.0.1:7777
```

### 2) Manager UI 操作

- **项目** Tab：创建项目、挂接成员、一键启动
- **任务看板** Tab：新建任务（直接选 assignee）+ 实时状态流转
- **成员池** Tab：成员管理 + 用模板库填 system prompt
- **审计** Tab：所有 Leader 操作的历史记录

### 3) Claude 终端里的命令

每个成员的 Claude 会话里可以用 `team.sh` 命令：

```bash
# 任务（实时协作）
team.sh task new <assignee> "标题" "描述"
team.sh task accept <TID>
team.sh task update <TID> "进度"
team.sh task done   <TID> "结果"

# Leader 管理（需要先 claim）
team.sh leader claim                     # 自认为 Leader
team.sh role set <mid> "新角色"          # 改成员角色
team.sh prompt set-member <mid>          # 改成员 system prompt（stdin 读）

# 收件箱（离线时的兜底）
team.sh inbox
```

## 📁 目录结构

```
collab/
├── manager/                    # Web Manager (Flask)
│   ├── server.py               # 主服务（路由 + 业务）
│   ├── session_mgr.py          # iTerm2 会话管理
│   ├── index.html              # UI
│   ├── static/
│   │   ├── app.js              # 前端逻辑
│   │   └── style.css
│   ├── start.sh / stop.sh      # 启停脚本
│   ├── projects.json           # 项目+成员（gitignore）
│   ├── tasks.json              # 任务（gitignore）
│   ├── audit.jsonl             # 审计（gitignore）
│   └── teams/                  # 自动生成的团队简报（gitignore）
├── scripts/
│   ├── team.sh                 # 成员协作主脚本
│   ├── open-team.sh            # 一键开团队所有 iTerm Tab
│   └── collab-manager.sh       # 命令行管理工具
├── workspaces/<pid>/           # 各项目工作空间（gitignore）
│   ├── inbox/                  # 成员收件箱
│   ├── tasks/{active,done}/    # 任务文件
│   └── log/                    # 历史归档
├── examples/                   # 启动示例（git 跟踪）
│   ├── projects.example.json
│   └── members.example.json
└── README.md
```

## 🔑 协作流程示例

假设团队有 alice（Leader）、bob、carol：

```
1. alice 在自己 Claude 终端创建任务并分派：
   $ team.sh task new bob "实现登录接口" "用 FastAPI + JWT"

2. bob 终端立即收到（Manager 通过 AppleScript 注入）：
   📨 [TASK-2026-001] @alice 分派给你: 《实现登录接口》—
      用 FastAPI + JWT | team.sh task accept TASK-2026-001 接受

3. bob 接受并开干：
   $ team.sh task accept TASK-2026-001 "好的，预计 30 min"
   → alice 终端收到：✅ @bob 已接受...

4. bob 中途汇报：
   $ team.sh task update TASK-2026-001 "已完成路由，开始写测试"

5. bob 完成：
   $ team.sh task done TASK-2026-001 "测试通过，已合到 main"
   → alice 终端收到：🎉 @bob 已完成 TASK-2026-001 — 结果：...
```

## 📐 架构核心

```
┌─────────────────────────────────────────────────────────────┐
│  Manager (Flask, http://127.0.0.1:7777)                     │
│  ├─ 项目 / 成员 / 任务 / 审计 / Leader 权限                  │
│  ├─ 团队简报生成器（注入到 Claude 的 system prompt）         │
│  └─ AppleScript → iTerm2 → 实时推送到各成员终端              │
└─────────────────────────────────────────────────────────────┘
                            ↓
       ┌──────────────────┼──────────────────┐
       ↓                  ↓                  ↓
┌───────────────┐ ┌───────────────┐ ┌───────────────┐
│ alice's claude │ │ bob's claude   │ │ carol's claude│
│ (iTerm2 Tab)   │ │ (iTerm2 Tab)   │ │ (iTerm2 Tab)  │
└───────────────┘ └───────────────┘ └───────────────┘
```

## 注意事项

1. **macOS only**：核心机制依赖 iTerm2 + AppleScript，其他平台需要改造 transport 层
2. **每个成员需要独立工作目录**：避免 CLAUDE.md 共享冲突
3. **首次启动注意**：从 examples/ 拷贝模板再改成自己的项目结构
4. **Manager 启动 3 次失败**：检查 7777 端口是否被占用 (`lsof -i :7777`)

## 路线图

- [x] 本地多成员协作 + 实时任务推送
- [x] Leader 权限模型 + 三层 system prompt
- [x] 审计日志 + Prompt 模板库
- [ ] **远程成员**（云端中继版本，独立项目 [collab-cloud](#)）
- [ ] **钉钉/飞书机器人 channel**（推送到群 + @机器人响应）

## License

私有项目，未授权外部使用。
