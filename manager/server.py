"""
Collab 团队管理 Web UI (v2)
- 成员是全局池子，可跨项目复用
- 项目通过 member_ids 引用成员
- 会话标签按 member_id 唯一 → 成员在任何项目中启动都被视为运行中
- 启动时自动注入团队上下文（该项目的成员名单+角色）
"""
import json
import os
import fcntl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from flask import Flask, jsonify, request, send_from_directory, abort

from session_mgr import (
    open_session,
    open_sessions_batch,
    close_session,
    list_running,
    is_running,
    running_member_ids,
    has_prior_claude_session,
    make_tag,
    write_to_session,
    _find_collab_window_id,
)


HERE = Path(__file__).resolve().parent
DATA_FILE = HERE / "projects.json"
TEAMS_DIR = HERE / "teams"   # 生成的团队上下文文件 (每次启动成员时重新生成)
STATIC_DIR = HERE / "static"
COLLAB_ROOT = HERE.parent    # ~/Object/collab
WORKSPACES_DIR = COLLAB_ROOT / "workspaces"
TEAMS_DIR.mkdir(exist_ok=True)
WORKSPACES_DIR.mkdir(exist_ok=True)

app = Flask(__name__, static_folder=str(STATIC_DIR), static_url_path="/static")


# ==================== 事件 Webhook (collab-cloud 集成点) ====================
# 用环境变量 COLLAB_WEBHOOKS=url1,url2 配置.
# 不设 = 完全无影响 (函数瞬间 return, 0 性能损耗).
# 设了 = 内部事件会以 fire-and-forget 方式 POST 到这些 URL.
COLLAB_WEBHOOKS: list[str] = [
    u.strip() for u in os.environ.get("COLLAB_WEBHOOKS", "").split(",") if u.strip()
]


def _emit_webhook(event_type: str, payload: dict) -> None:
    """把内部事件推给所有订阅的 webhook URL.

    fire-and-forget: 后台线程发送, 不阻塞主流程, 不影响 API 响应时间.
    任何 URL 失败/超时静默忽略.
    """
    if not COLLAB_WEBHOOKS:
        return  # 99% 用户走这条短路

    body = {"type": event_type, "ts": time.time(), **payload}
    try:
        body_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
    except Exception:
        return

    def _post_all() -> None:
        for url in COLLAB_WEBHOOKS:
            try:
                req = urllib.request.Request(
                    url,
                    data=body_bytes,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                resp = urllib.request.urlopen(req, timeout=2)
                resp.read()
                resp.close()
                if os.environ.get("COLLAB_WEBHOOK_DEBUG"):
                    print(f"[webhook] ✅ POST {url} - {event_type}", flush=True)
            except Exception as e:
                if os.environ.get("COLLAB_WEBHOOK_DEBUG"):
                    print(f"[webhook] ❌ POST {url} - {event_type}: {type(e).__name__}: {e}", flush=True)

    threading.Thread(target=_post_all, daemon=True).start()


# ==================== 数据层（带文件锁 + 自动迁移） ====================
def _migrate(data: dict) -> tuple[dict, bool]:
    """version 迁移 + 新字段补默认值. 返回 (data, dirty) — dirty=True 表示需要回写"""
    dirty = False

    # v1 → v2
    if data.get("version", 1) < 2:
        all_members = []
        seen_ids = set()
        for p in data.get("projects", []):
            ids = []
            for m in p.get("members", []):
                if m["id"] not in seen_ids:
                    all_members.append(m)
                    seen_ids.add(m["id"])
                ids.append(m["id"])
            p["member_ids"] = ids
            p.pop("members", None)
        data["members"] = all_members
        data["version"] = 2
        dirty = True

    # 远程协作字段补默认
    for p in data.get("projects", []):
        if "remote_enabled" not in p:
            p["remote_enabled"] = False
            dirty = True
        if "relay_config" not in p:
            p["relay_config"] = {"url": "", "team_id": "", "team_secret": ""}
            dirty = True
        if "invites" not in p:
            p["invites"] = []
            dirty = True
    for m in data.get("members", []):
        if "transport" not in m:
            m["transport"] = "local"
            dirty = True

    return data, dirty


def _load() -> dict:
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_SH)
        try:
            data = json.load(f)
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    migrated, dirty = _migrate(data)
    if dirty:
        _save(migrated)
    return migrated


def _save(data: dict) -> None:
    tmp = DATA_FILE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    os.replace(tmp, DATA_FILE)


def _next_id(data: dict, key: str, prefix: str) -> str:
    seq = data.get(key, 1)
    data[key] = seq + 1
    return f"{prefix}{seq}"


# ============ 语义 ID 支持 + 老 members.json 同步 ============
import re as _re

SEMANTIC_ID_RE = _re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


def _project_workspace(pid: str) -> Path:
    """返回某个项目的 workspace 目录，不存在就创建"""
    ws = WORKSPACES_DIR / pid
    ws.mkdir(exist_ok=True)
    (ws / "tasks" / "active").mkdir(parents=True, exist_ok=True)
    (ws / "tasks" / "done").mkdir(parents=True, exist_ok=True)
    (ws / "inbox").mkdir(exist_ok=True)
    (ws / "log").mkdir(exist_ok=True)
    return ws


def _sync_project_workspace(data: dict, pid: str) -> None:
    """把某个项目的成员列表同步到 workspaces/<pid>/members.json
    同时确保每个成员有对应的 inbox 文件
    """
    proj = _find_project(data, pid)
    if not proj:
        return
    ws = _project_workspace(pid)
    member_ids = set(proj.get("member_ids", []))
    members_in_project = [
        m for m in data.get("members", []) if m["id"] in member_ids
    ]
    # 读取或初始化 workspace 的 members.json
    mf = ws / "members.json"
    payload = {}
    if mf.exists():
        try:
            payload = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            payload = {}
    payload["version"] = payload.get("version", 1)
    payload["next_task_seq"] = payload.get("next_task_seq", 1)
    payload["members"] = [
        {
            "id": m["id"],
            "name": m["name"],
            "project_path": m["project_path"],
            "role": m.get("role", ""),
            "skills": m.get("skills", []),
            "added_at": m.get("added_at", time.strftime("%Y-%m-%d")),
        }
        for m in members_in_project
    ]
    tmp = mf.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, mf)
    # 确保 inbox 文件
    for m in members_in_project:
        (ws / "inbox" / f"{m['id']}.md").touch(exist_ok=True)


def _sync_all_workspaces(data: dict) -> None:
    """同步所有项目的 workspace"""
    for proj in data.get("projects", []):
        _sync_project_workspace(data, proj["id"])


def _save_with_sync(data: dict) -> None:
    _save(data)
    try:
        _sync_all_workspaces(data)
    except Exception as e:
        print(f"[warn] sync workspaces failed: {e}")


def _find_project(data: dict, pid: str):
    return next((p for p in data["projects"] if p["id"] == pid), None)


def _find_member(data: dict, mid: str):
    return next((m for m in data["members"] if m["id"] == mid), None)


def _projects_of_member(data: dict, mid: str) -> list[dict]:
    return [p for p in data["projects"] if mid in p.get("member_ids", [])]


# ==================== 团队上下文生成 ====================
def generate_team_brief(data: dict, project: dict, member: dict) -> str:
    """为某个成员生成这个项目的团队上下文（Markdown）"""
    teammates = [
        _find_member(data, mid)
        for mid in project.get("member_ids", [])
        if mid != member["id"]
    ]
    teammates = [t for t in teammates if t]

    lines = [
        f"# 🎯 团队上下文：{project['name']}",
        "",
        "> 这段信息由 Collab Manager 自动注入到你的 system prompt，",
        "> 用于告诉你当前所在团队的成员、各自角色、以及协作方式。",
        "",
        "## 你的身份",
        f"- **姓名**: {member['name']}",
        f"- **成员 ID**: `{member['id']}`（在 collab 系统中用此 ID 通信）",
        f"- **角色**: {member.get('role') or '未指定'}",
        f"- **工作目录**: `{member['project_path']}`",
        "",
        f"## 你所在的项目团队：{project['name']}",
    ]
    if project.get("description"):
        lines.append(f"> {project['description']}")
    lines.append("")

    if teammates:
        lines.append(f"## 你的队友（{len(teammates)} 位）")
        for t in teammates:
            role = t.get("role") or "未指定角色"
            lines.append(
                f"- **{t['name']}** (`{t['id']}`) — {role}"
            )
            lines.append(f"    - 工作目录: `{t['project_path']}`")
        lines.append("")
        ids_csv = ", ".join(f"`{t['id']}`" for t in teammates)
        lines.append(f"**队友 ID 快查**: {ids_csv}")
        lines.append("")
    else:
        lines.append("## 你的队友")
        lines.append("_目前这个项目只有你一个成员。_")
        lines.append("")

    # team.sh 脚本路径不变；工作区由 COLLAB_WORKSPACE 环境变量决定（Manager 自动注入）
    ts = "~/Object/collab/scripts/team.sh"
    lines.extend([
        "## 协作机制：实时任务 + 文件日志",
        "",
        "### ⭐ 实时任务系统（推荐）",
        "任务状态机：`todo`（待接受） → `in_progress`（进行中） → `done`（完成）。",
        "**每次状态变化都会实时推送到对方终端**（你会以用户消息的形式看到 `📨/✅/💬/🎉` 开头的提示）。",
        "",
        "```bash",
        "# 📤 把任务派给队友（立即推送到对方终端）",
        f'{ts} task new <队友ID> "任务标题" "可选的详细描述"',
        "",
        "# 📥 接到 @你 的新任务（终端会出现 📨 [TASK-xxx] @xxx 分派给你...）",
        f"{ts} task accept <TASK-ID>             # 接受任务 → 通知创建者",
        f'{ts} task update <TASK-ID> "进度描述"   # 汇报进度 → 推送给对方',
        f'{ts} task done <TASK-ID> "完成结果"     # 标记完成 → 通知创建者',
        f'{ts} task cancel <TASK-ID> "原因"       # 取消任务',
        f"{ts} task reassign <TASK-ID> <新队友ID> # 转派",
        "",
        "# 📋 查看",
        f"{ts} task list                          # 本项目所有任务（按状态分组）",
        f"{ts} task show <TASK-ID>                # 任务详情 + 完整时间线",
        "```",
        "",
        "### 📬 收件箱（离线回退）",
        "对方终端未开时，消息会写入收件箱：",
        "```bash",
        f"{ts} inbox           # 查看自己的收件箱",
        f"{ts} inbox-clear     # 清空（归档到 log/）",
        "```",
        "",
        "**核心规则（必须遵守）**：",
        f"1. **只管你自己的项目** (`{member['project_path']}`)：只修改自己工作目录内的代码/文件，绝不动其他成员的项目目录；",
        "2. **发现问题通知相关成员**：遇到超出你职责范围的问题或需求，立即 `task new <队友ID>` 把任务分派出去，而不是自己动手改别人的代码；",
        "3. **收到分派后**：先 `task accept`（让对方知道你开始了），中途 `task update` 汇报关键进展，完成后 `task done`；",
        f"4. 完整时间线记录在 `$COLLAB_WORKSPACE/tasks/active/TASK-*.md`，权威数据在 Manager 的 `tasks.json`；",
        "5. 你已通过 Manager 启动，所以 `COLLAB_MANAGER_URL` / `COLLAB_PROJECT_ID` / `COLLAB_MEMBER_ID` 环境变量已设好，`team.sh` 会自动走实时模式。",
    ])

    # ===== 项目级 system prompt（团队共享上下文） =====
    proj_sp = (project.get("system_prompt") or "").strip()
    if proj_sp:
        lines.extend([
            "",
            "---",
            f"## 📌 项目级指令 — {project['name']}",
            "> 以下内容由项目 Leader 配置，项目所有成员共享。",
            "",
            proj_sp,
        ])

    # ===== 成员级 system prompt（个人专属指令） =====
    mem_sp = (member.get("system_prompt") or "").strip()
    if mem_sp:
        lines.extend([
            "",
            "---",
            f"## 🎯 你的个人指令 — @{member['id']}",
            "> 以下内容由 Leader 为你配置（技术栈 / 代码风格 / 职责边界 / 禁区）。",
            "",
            mem_sp,
        ])

    # ===== Leader 章节（区分身份） =====
    leader_id = (project.get("leader_id") or "").strip()
    is_leader = leader_id and leader_id == member["id"]
    lines.append("")
    lines.append("---")
    if is_leader:
        lines.extend([
            f"## 👑 你是本项目的 Leader",
            "",
            "作为 Leader，你负责：",
            "1. **定义分工** — 每个成员的 role（角色描述）和 system_prompt（技术栈/职责/禁区）由你配置",
            "2. **完善团队协议** — 项目级 system_prompt 是所有成员共享的共识（业务规则、技术规范、产出标准等）",
            "3. **任务调度** — 根据分工把任务分派给合适的成员，收到完成反馈后验收",
            "4. **转让与交接** — 阶段性可把 Leader 转给其他成员（`team.sh leader set <id>`）",
            "",
            "### Leader 专用命令",
            "```bash",
            "# 查看/修改成员角色（短描述，比如 \"风控官\" / \"后端开发\"）",
            "team.sh role show <mid>",
            "team.sh role set  <mid> \"新角色\"",
            "",
            "# 编辑项目级 system_prompt（所有成员共享）",
            "team.sh prompt show-project",
            "team.sh prompt set-project          # 从 stdin 读多行内容",
            "",
            "# 编辑成员级 system_prompt（某成员专属）",
            "team.sh prompt show-member <mid>",
            "team.sh prompt set-member  <mid>    # 从 stdin 读多行内容",
            "",
            "# Leader 转让",
            "team.sh leader show",
            "team.sh leader set <new_leader_id>",
            "```",
            "",
            "**重要**：修改 system_prompt 后，对应成员的会话需要重启才能生效。",
            "告知对方：`team.sh task assign <mid> <任务> \"请重启你的会话以应用新 system_prompt\"` 或者你直接在 Manager UI 点重启。",
        ])
    elif leader_id:
        lines.extend([
            f"## 👑 项目 Leader：@{leader_id}",
            "",
            f"本项目的 Leader 是 **@{leader_id}**，他负责定义团队分工和各成员的 system_prompt。",
            "",
            "**如果你发现自己的职责边界/技术栈/禁区需要调整**，不要擅自修改（你没权限），请：",
            f"- 用 `team.sh task new {leader_id} \"调整 @{member['id']} 的 system_prompt\" \"具体建议: ...\"` 提请 Leader 审议",
            "- 或者直接在任务里讨论清楚，Leader 会来更新",
        ])
    else:
        lines.extend([
            f"## 👑 项目 Leader：未指定",
            "",
            "本项目尚未指定 Leader（团队负责人）。任何成员都可以主动 `claim`：",
            "```bash",
            "team.sh leader claim      # 自认为 Leader（仅在无 Leader 时可用）",
            "```",
            "**建议**：项目经理 / 团队负责人角色的成员应该 claim 以便后续管理分工。",
        ])

    return "\n".join(lines)


def write_team_brief(data: dict, project: dict, member: dict) -> Path:
    """把团队简报写到 teams/<pid>-<mid>.md 便于查看 + 注入"""
    content = generate_team_brief(data, project, member)
    fp = TEAMS_DIR / f"{project['id']}-{member['id']}.md"
    fp.write_text(content, encoding="utf-8")
    return fp


# ==================== 路由：首页 ====================
@app.get("/")
def index():
    return send_from_directory(str(HERE), "index.html")


# ==================== 路由：数据聚合（前端主拉取点） ====================
@app.get("/api/data")
def get_data():
    data = _load()
    running = running_member_ids()
    # 装饰成员状态
    for m in data.get("members", []):
        m["running"] = m["id"] in running
        m["has_history"] = has_prior_claude_session(m.get("project_path", ""))
        m["in_projects"] = [
            {"id": p["id"], "name": p["name"]}
            for p in _projects_of_member(data, m["id"])
        ]
    # 装饰项目状态
    for p in data.get("projects", []):
        member_ids = p.get("member_ids", [])
        p["member_count"] = len(member_ids)
        p["running_count"] = sum(1 for mid in member_ids if mid in running)
    return jsonify(data)


# ==================== 路由：项目 CRUD ====================
@app.post("/api/projects")
def create_project():
    body = request.get_json(force=True) or {}
    name = (body.get("name") or "").strip()
    if not name:
        return jsonify({"error": "name 必填"}), 400
    data = _load()
    pid = _next_id(data, "next_project_seq", "p")
    proj = {
        "id": pid,
        "name": name,
        "description": (body.get("description") or "").strip(),
        "layout": _normalize_layout(body.get("layout")),
        "auto_poll": body.get("auto_poll", True),
        "poll_interval": (body.get("poll_interval") or "30s").strip(),
        "startup_prompt": (body.get("startup_prompt") or "").strip() if "startup_prompt" in body else DEFAULT_STARTUP_PROMPT,
        "system_prompt": (body.get("system_prompt") or "").strip(),   # 项目级共享指令（所有成员看）
        "leader_id": (body.get("leader_id") or "").strip(),           # 项目 Leader（团队负责人，可配置团队/成员 system_prompt）
        # 🌐 远程协作 (collab-cloud 集成) — 默认全部关闭
        "remote_enabled": False,
        "relay_config": {
            # url / team_id / team_secret 三个字段都需要 Leader 显式设置
            "url": "",
            "team_id": "",
            "team_secret": "",
        },
        "invites": [],     # 邀请记录: [{id, mid, role, created_at, expires_at, used_at, created_by}]
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "member_ids": [],
    }
    data["projects"].append(proj)
    _save_with_sync(data)
    return jsonify(proj), 201


DEFAULT_STARTUP_PROMPT = "简要介绍你自己：身份、职责边界、负责项目的技术栈概况。然后检查收件箱。"


def _parse_layout(v) -> tuple[str, int, int]:
    """解析布局字符串 → (type, rows, cols)
    "2x3" → ("split", 2, 3)
    "tab"  → ("tab", 0, 0)
    "window" → ("window", 0, 0)
    "auto" → ("auto", 0, 0)
    """
    v = (v or "").strip().lower()
    if v in ("tab", "window", "auto"):
        return (v, 0, 0)
    import re
    m = re.match(r"^(\d+)\s*[x×]\s*(\d+)$", v)
    if m:
        return ("split", int(m.group(1)), int(m.group(2)))
    # 默认自动
    return ("auto", 0, 0)


def _normalize_layout(v):
    tp, r, c = _parse_layout(v)
    if tp == "split":
        return f"{r}x{c}"
    return tp


@app.patch("/api/projects/<pid>")
def update_project(pid):
    body = request.get_json(force=True) or {}
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)
    if "name" in body:
        v = (body["name"] or "").strip()
        if v:
            proj["name"] = v
    if "description" in body:
        proj["description"] = (body["description"] or "").strip()
    if "layout" in body:
        proj["layout"] = _normalize_layout(body["layout"])
    if "auto_poll" in body:
        proj["auto_poll"] = bool(body["auto_poll"])
    if "poll_interval" in body:
        proj["poll_interval"] = (body["poll_interval"] or "30s").strip()
    if "startup_prompt" in body:
        proj["startup_prompt"] = (body["startup_prompt"] or "").strip()
    actor = (body.get("actor") or "").strip()
    # system_prompt 需要 Leader 校验（如 body 里有 actor）
    if "system_prompt" in body:
        err = _require_leader_if_actor(body, proj, "修改项目 system_prompt")
        if err: return err
        old_sp = proj.get("system_prompt", "")
        new_sp = (body["system_prompt"] or "").strip()
        if old_sp != new_sp:
            proj["system_prompt"] = new_sp
            _audit_log(actor, "project.system_prompt", pid,
                       before=old_sp, after=new_sp,
                       context={"project_name": proj["name"]})
    if "leader_id" in body:
        err = _require_leader_if_actor(body, proj, "转让/设置 Leader", allow_claim_when_empty=True)
        if err: return err
        new_lid = (body["leader_id"] or "").strip()
        # 校验 new_leader 必须是项目成员
        if new_lid and new_lid not in proj.get("member_ids", []):
            return jsonify({"error": f"{new_lid} 不是项目成员"}), 400
        old_lid = proj.get("leader_id", "")
        if old_lid != new_lid:
            proj["leader_id"] = new_lid
            _audit_log(actor, "project.leader", pid,
                       before=old_lid, after=new_lid,
                       context={"project_name": proj["name"]})

    # 🌐 远程协作 (Leader-only)
    if "remote_enabled" in body:
        err = _require_leader_if_actor(body, proj, "启用/关闭远程协作")
        if err: return err
        new_re = bool(body["remote_enabled"])
        old_re = bool(proj.get("remote_enabled", False))
        # 启用前必须先有 Leader
        if new_re and not (proj.get("leader_id") or "").strip():
            return jsonify({"error": "启用远程协作前必须先指定项目 Leader"}), 400
        # 启用前 relay_config 必须填齐
        if new_re:
            rc = body.get("relay_config") or proj.get("relay_config") or {}
            if not all(rc.get(k) for k in ("url", "team_id", "team_secret")):
                return jsonify({"error": "启用远程协作前必须配置 url / team_id / team_secret"}), 400
        if new_re != old_re:
            proj["remote_enabled"] = new_re
            _audit_log(actor, "project.remote_enabled", pid,
                       before=old_re, after=new_re,
                       context={"project_name": proj["name"]})

    if "relay_config" in body:
        err = _require_leader_if_actor(body, proj, "修改 Relay 配置")
        if err: return err
        rc_in = body.get("relay_config") or {}
        old_rc = proj.get("relay_config", {})
        new_rc = {
            "url": (rc_in.get("url") or old_rc.get("url") or "").strip(),
            "team_id": (rc_in.get("team_id") or old_rc.get("team_id") or "").strip(),
            "team_secret": (rc_in.get("team_secret") or old_rc.get("team_secret") or "").strip(),
        }
        if new_rc != old_rc:
            proj["relay_config"] = new_rc
            # 审计时不暴露 secret 的实际值
            _audit_log(actor, "project.relay_config", pid,
                       before={"url": old_rc.get("url",""), "team_id": old_rc.get("team_id",""),
                               "team_secret_set": bool(old_rc.get("team_secret"))},
                       after={"url": new_rc["url"], "team_id": new_rc["team_id"],
                              "team_secret_set": bool(new_rc["team_secret"])},
                       context={"project_name": proj["name"]})

    _save_with_sync(data)
    return jsonify(proj)


def _require_leader_if_actor(body: dict, proj: dict, action_desc: str, allow_claim_when_empty: bool = False):
    """如 body 里有 actor，则必须是项目的 Leader 才能继续。
    allow_claim_when_empty=True 时，在项目没设置 Leader 的情况下，任何成员都能操作（用于首次 claim）。
    返回 (err_response, status_code) 或 None（通过）
    """
    actor = (body.get("actor") or "").strip()
    if not actor:
        return None  # 无 actor = Manager UI 直接操作，放行
    leader_id = (proj.get("leader_id") or "").strip()
    if not leader_id and allow_claim_when_empty:
        # 项目尚无 Leader，任何成员都能 claim（但必须是项目成员）
        if actor not in proj.get("member_ids", []):
            return jsonify({"error": f"{actor} 不是项目成员，不能 claim Leader"}), 403
        return None
    if actor != leader_id:
        return jsonify({
            "error": f"只有项目 Leader (@{leader_id or '未设置'}) 才能{action_desc}",
            "your_id": actor,
            "leader_id": leader_id,
        }), 403
    return None


@app.delete("/api/projects/<pid>")
def delete_project(pid):
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)
    # 不删除成员本身（它们可能属于别的项目）；也不主动关窗
    data["projects"] = [p for p in data["projects"] if p["id"] != pid]
    _save_with_sync(data)
    return jsonify({"ok": True})


# ==================== 路由：成员 CRUD（全局池） ====================
@app.post("/api/members")
def create_member():
    body = request.get_json(force=True) or {}
    name = (body.get("name") or "").strip()
    project_path = (body.get("project_path") or "").strip()
    custom_id = (body.get("id") or "").strip().lower()
    if not name or not project_path:
        return jsonify({"error": "name 和 project_path 必填"}), 400
    data = _load()
    if custom_id:
        if not SEMANTIC_ID_RE.match(custom_id):
            return jsonify({"error": "ID 只能用小写字母/数字/-/_，且以字母开头，32 字符内"}), 400
        if any(m["id"] == custom_id for m in data["members"]):
            return jsonify({"error": f"ID '{custom_id}' 已存在"}), 400
        mid = custom_id
    else:
        mid = _next_id(data, "next_member_seq", "m")
    member = {
        "id": mid,
        "name": name,
        "project_path": os.path.expanduser(project_path),
        "role": (body.get("role") or "").strip(),
        "launch_command": (body.get("launch_command") or "").strip() or "claude",
        "iterm_profile": (body.get("iterm_profile") or "").strip(),
        "system_prompt": (body.get("system_prompt") or "").strip(),   # 成员级个性指令
        "transport": (body.get("transport") or "local").strip(),       # 'local' | 'remote'
    }
    data["members"].append(member)
    _save_with_sync(data)
    return jsonify(member), 201


@app.patch("/api/members/<mid>")
def update_member(mid):
    body = request.get_json(force=True) or {}
    data = _load()
    m = _find_member(data, mid)
    if not m:
        abort(404)
    # Leader 权限校验：如 body 里有 actor，需要是该成员所在"某个项目"的 Leader
    actor = (body.get("actor") or "").strip()
    if actor:
        # 取 project_id 限定范围，或扫所有项目
        scope_pid = (body.get("project_id") or "").strip()
        allowed = False
        for p in data.get("projects", []):
            if scope_pid and p["id"] != scope_pid:
                continue
            if mid in p.get("member_ids", []) and (p.get("leader_id") or "") == actor:
                allowed = True
                break
        if not allowed:
            return jsonify({
                "error": f"只有 @{mid} 所在项目的 Leader 才能修改其配置",
                "your_id": actor,
            }), 403
        # Leader 权限只允许修改 role / system_prompt / transport（不能改别人的路径/启动命令）
        allowed_keys = {"role", "system_prompt", "transport"}
    else:
        allowed_keys = {"name", "project_path", "role", "launch_command", "iterm_profile", "system_prompt", "transport"}

    for k in ("name", "project_path", "role", "launch_command", "iterm_profile", "system_prompt", "transport"):
        if k in body and k in allowed_keys:
            v = (body[k] or "").strip()
            if k == "project_path":
                v = os.path.expanduser(v)
            # transport 只允许 'local' / 'remote'，否则忽略
            if k == "transport" and v not in ("local", "remote"):
                continue
            old_v = m.get(k, "local" if k == "transport" else "")
            if old_v != v:
                m[k] = v
                # 审计 role / system_prompt / transport（其他字段改动一般是自维护）
                if k in ("role", "system_prompt", "transport"):
                    _audit_log(actor, f"member.{k}", mid,
                               before=old_v, after=v,
                               context={"member_name": m.get("name","")})
    _save_with_sync(data)
    return jsonify(m)


@app.delete("/api/members/<mid>")
def delete_member(mid):
    data = _load()
    m = _find_member(data, mid)
    if not m:
        abort(404)
    # 关窗 + 从所有项目中解绑 + 删除
    close_session(mid)
    for p in data["projects"]:
        p["member_ids"] = [x for x in p.get("member_ids", []) if x != mid]
    data["members"] = [x for x in data["members"] if x["id"] != mid]
    _save_with_sync(data)
    return jsonify({"ok": True})


# ==================== 路由：项目 ↔ 成员 挂接 ====================
@app.put("/api/projects/<pid>/members")
def set_project_members(pid):
    """批量设置项目的成员列表（picker 保存用）"""
    body = request.get_json(force=True) or {}
    member_ids = body.get("member_ids") or []
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)
    # 校验所有 id 都存在
    valid = {m["id"] for m in data["members"]}
    proj["member_ids"] = [mid for mid in member_ids if mid in valid]
    _save_with_sync(data)
    return jsonify({"ok": True, "member_ids": proj["member_ids"]})


@app.post("/api/projects/<pid>/link/<mid>")
def link_member(pid, mid):
    data = _load()
    proj = _find_project(data, pid)
    m = _find_member(data, mid)
    if not proj or not m:
        abort(404)
    if mid not in proj.get("member_ids", []):
        proj.setdefault("member_ids", []).append(mid)
        _save_with_sync(data)
    return jsonify({"ok": True})


@app.delete("/api/projects/<pid>/link/<mid>")
def unlink_member(pid, mid):
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)
    proj["member_ids"] = [x for x in proj.get("member_ids", []) if x != mid]
    _save_with_sync(data)
    return jsonify({"ok": True})


# ==================== 路由：会话启停 ====================
def _build_member_spec(data: dict, project: dict, member: dict) -> dict:
    """为启动一个成员准备所有参数（cmd/badge/env）—— 给 open_session 或 open_sessions_batch 用"""
    brief_path = write_team_brief(data, project, member)
    tag = make_tag(member["id"])
    display_name = f"{tag} {member['name']} @ {project['name']}"
    brief_arg = str(brief_path)

    parts = [
        "--name " + json_quote(display_name),
        '--append-system-prompt "$(cat ' + json_quote(brief_arg) + ')"',
    ]
    base_cmd = (member.get("launch_command") or "claude").strip() or "claude"
    augmented = base_cmd + " " + " ".join(parts)

    # 不显示 iTerm2 badge 水印（团队名/成员名背景）
    badge_text = ""

    ws_path = str(_project_workspace(project["id"]))
    env_prefix = (
        f"export COLLAB_MEMBER_ID={json_quote(member['id'])} && "
        f"export COLLAB_WORKSPACE={json_quote(ws_path)} && "
        f"export COLLAB_PROJECT_ID={json_quote(project['id'])} && "
        f"export COLLAB_MANAGER_URL={json_quote(os.environ.get('COLLAB_MANAGER_URL', 'http://127.0.0.1:7777'))} && "
    )

    return {
        "member_id": member["id"],
        "member_name": member["name"],
        "project_path": member["project_path"],
        "launch_command": augmented,
        "iterm_profile": member.get("iterm_profile", ""),
        "badge": badge_text,
        "env_prefix": env_prefix,
        "project_id": project["id"],
    }


def _launch_member_in_project(data: dict, project: dict, member: dict) -> dict:
    """单成员启动：在同团队窗口里加 Tab，或新开窗口"""
    spec = _build_member_spec(data, project, member)
    return open_session(**spec)


def json_quote(s: str) -> str:
    """shell 安全转义（简单版，用双引号包 + 转义内部双引号）"""
    return "'" + s.replace("'", "'\\''") + "'"


_PROMPT_FILE_SUPPORT_CACHE: dict[str, bool] = {}


def supports_prompt_file() -> bool:
    """检查 claude 是否支持 --append-system-prompt-file"""
    if "r" in _PROMPT_FILE_SUPPORT_CACHE:
        return _PROMPT_FILE_SUPPORT_CACHE["r"]
    import subprocess
    try:
        r = subprocess.run(
            ["bash", "-lc", "claude --help 2>&1 | grep -q append-system-prompt-file"],
            timeout=3,
        )
        ok = r.returncode == 0
    except Exception:
        ok = False
    _PROMPT_FILE_SUPPORT_CACHE["r"] = ok
    return ok


@app.post("/api/projects/<pid>/start")
def start_project(pid):
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)

    layout_str = proj.get("layout") or "2x2"
    layout_type, layout_rows, layout_cols = _parse_layout(layout_str)
    to_launch = []
    skipped_members = []
    for mid in proj.get("member_ids", []):
        m = _find_member(data, mid)
        if not m:
            continue
        if is_running(mid):
            skipped_members.append(m)
        else:
            to_launch.append(m)

    results = []
    started = 0
    failed = 0

    # 走批量分屏路径的条件：
    # - layout_type 是 "split" 或 "auto"
    # - 待启动成员 >= 2
    # - 没有已存在的 collab 窗口
    use_batch = (
        layout_type in ("split", "auto")
        and len(to_launch) >= 2
        and not _find_collab_window_id(project_id=proj["id"])
    )

    if use_batch:
        specs = [_build_member_spec(data, proj, m) for m in to_launch]
        r = open_sessions_batch(specs, rows=layout_rows, cols=layout_cols, project_id=proj["id"])
        if r.get("ok"):
            for s in r.get("sessions", []):
                started += 1
                results.append({
                    "member_id": s["member_id"],
                    "ok": True,
                    "session_id": s["session_id"],
                })
        else:
            failed = len(to_launch)
            for m in to_launch:
                results.append({
                    "member_id": m["id"],
                    "ok": False,
                    "error": r.get("error", "batch 启动失败"),
                })
    else:
        # 单开模式（layout == tab/window，或只有 1 个待启动，或已有 collab 窗口）
        for m in to_launch:
            r = _launch_member_in_project(data, proj, m)
            r["member_id"] = m["id"]
            r["member_name"] = m["name"]
            if r.get("ok"):
                started += 1
            else:
                failed += 1
            results.append(r)
            time.sleep(0.3)

    for m in skipped_members:
        results.append({
            "member_id": m["id"],
            "member_name": m["name"],
            "ok": True,
            "skipped": True,
            "reason": "already_running",
        })

    # 启动后延迟发送：① startup_prompt（自我介绍）② /loop（自动轮询）
    auto_poll = proj.get("auto_poll", True)
    startup = proj.get("startup_prompt", DEFAULT_STARTUP_PROMPT)
    poll_sent = False
    if started > 0 and (startup or auto_poll):
        def _delayed_init():
            time.sleep(10)  # 等 claude 启动（trust 确认 + 加载）
            mids = proj.get("member_ids", [])
            # ① 发 startup prompt
            if startup:
                for mid in mids:
                    if is_running(mid):
                        write_to_session(mid, startup)
                        time.sleep(0.5)
                time.sleep(3)  # 给 Claude 几秒处理介绍
            # ② 发 /loop
            if auto_poll:
                interval = proj.get("poll_interval", "30s")
                ts = "~/Object/collab/scripts/team.sh"
                loop_cmd = f"/loop {interval} 运行 {ts} inbox 查看收件箱，如果有新任务或消息就按要求处理"
                for mid in mids:
                    if is_running(mid):
                        write_to_session(mid, loop_cmd)
                        time.sleep(0.3)
        import threading
        threading.Thread(target=_delayed_init, daemon=True).start()
        poll_sent = True

    return jsonify({
        "ok": True,
        "layout_used": "batch-" + layout_str if use_batch else "single",
        "auto_poll_queued": poll_sent,
        "summary": {
            "started": started,
            "skipped": len(skipped_members),
            "failed": failed,
            "total": len(proj.get("member_ids", [])),
        },
        "results": results,
    })


@app.post("/api/projects/<pid>/stop")
def stop_project(pid):
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)
    results = []
    for mid in proj.get("member_ids", []):
        r = close_session(mid)
        r["member_id"] = mid
        results.append(r)
    return jsonify({"ok": True, "results": results})


@app.post("/api/projects/<pid>/relayout")
def relayout_project(pid):
    """一键重排：优雅关闭所有成员 → 用当前 layout 设置重新批量启动
    前端可以先 PATCH layout → 再调这个端点
    """
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)
    # 优雅关闭
    for mid in proj.get("member_ids", []):
        close_session(mid, graceful=True)
    time.sleep(0.5)
    # 重新启动（此时 collab 窗口已关，会走 batch 路径）
    return start_project(pid)


@app.post("/api/projects/<pid>/members/<mid>/start")
def start_member_in_project(pid, mid):
    data = _load()
    proj = _find_project(data, pid)
    m = _find_member(data, mid)
    if not proj or not m:
        abort(404)
    if is_running(mid):
        return jsonify({"ok": True, "skipped": True})
    r = _launch_member_in_project(data, proj, m)
    return jsonify(r)


@app.post("/api/projects/<pid>/members/<mid>/restart")
def restart_member_in_project(pid, mid):
    """重启成员 — 用于应用新的 system_prompt / role"""
    data = _load()
    proj = _find_project(data, pid)
    m = _find_member(data, mid)
    if not proj or not m:
        abort(404)
    # 优雅关闭（让 Claude 先落盘）
    if is_running(mid):
        close_session(mid, graceful=True)
        # close_session 里有延迟，这里再等一点点保险
        time.sleep(0.3)
    # 启动
    r = _launch_member_in_project(data, proj, m)
    return jsonify({"ok": True, "restarted": True, "result": r})


@app.post("/api/projects/<pid>/poll")
def start_poll(pid):
    """给项目所有运行中的成员发 /loop 轮询命令"""
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)
    interval = proj.get("poll_interval", "30s")
    ts = "~/Object/collab/scripts/team.sh"
    loop_cmd = f"/loop {interval} 运行 {ts} inbox 查看收件箱，如果有新任务或消息就按要求处理"
    results = []
    for mid in proj.get("member_ids", []):
        if is_running(mid):
            r = write_to_session(mid, loop_cmd)
            r["member_id"] = mid
            results.append(r)
    return jsonify({"ok": True, "command": loop_cmd, "results": results})


@app.post("/api/projects/<pid>/poll/stop")
def stop_poll(pid):
    """给项目所有运行中的成员发 /loop stop"""
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)
    results = []
    for mid in proj.get("member_ids", []):
        if is_running(mid):
            r = write_to_session(mid, "/loop stop")
            r["member_id"] = mid
            results.append(r)
    return jsonify({"ok": True, "results": results})


@app.post("/api/projects/<pid>/broadcast")
def broadcast(pid):
    """向项目所有运行中成员广播一条文本（相当于在每个窗口里同时打字）"""
    body = request.get_json(force=True) or {}
    text = (body.get("text") or "").strip()
    if not text:
        return jsonify({"error": "text 必填"}), 400
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)
    results = []
    for mid in proj.get("member_ids", []):
        if is_running(mid):
            r = write_to_session(mid, text)
            r["member_id"] = mid
            results.append(r)
    return jsonify({"ok": True, "results": results})


@app.post("/api/members/<mid>/stop")
def stop_member_global(mid):
    """全局停一个成员（关所有相关窗口）"""
    r = close_session(mid)
    return jsonify(r)


# ==================== 路由：工具 ====================
# ==================== 路由：协作日志 ====================
@app.get("/api/projects/<pid>/collab")
def get_collab_log(pid):
    """获取某个项目的协作全貌：活跃任务、已完成任务、各成员 inbox"""
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)
    ws = _project_workspace(pid)

    # 活跃任务
    active_tasks = []
    active_dir = ws / "tasks" / "active"
    for f in sorted(active_dir.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True):
        content = f.read_text(encoding="utf-8")
        lines = content.split("\n")
        title = lines[0].lstrip("# ").strip() if lines else f.stem
        # 提取元信息
        status = creator = owner = updated = ""
        for ln in lines[1:10]:
            if "状态" in ln:
                status = ln.split(":")[-1].strip().strip("*")
            elif "创建者" in ln:
                creator = ln.split(":")[-1].strip().strip("*")
            elif "当前负责" in ln:
                owner = ln.split(":")[-1].strip().strip("*")
            elif "更新时间" in ln:
                updated = ln.split(":", 1)[-1].strip().strip("*")
        # 时间线条目
        timeline = []
        for ln in lines:
            if ln.startswith("### "):
                timeline.append(ln.lstrip("# ").strip())
        active_tasks.append({
            "id": f.stem,
            "title": title,
            "status": status,
            "creator": creator,
            "owner": owner,
            "updated": updated,
            "timeline_count": len(timeline),
            "timeline_last": timeline[-1] if timeline else "",
            "content": content,
        })

    # 已完成任务（最近 10 个）
    done_tasks = []
    done_dir = ws / "tasks" / "done"
    done_files = sorted(done_dir.glob("*.md"), key=lambda x: x.stat().st_mtime, reverse=True)[:10]
    for f in done_files:
        content = f.read_text(encoding="utf-8")
        lines = content.split("\n")
        title = lines[0].lstrip("# ").strip() if lines else f.stem
        done_tasks.append({"id": f.stem, "title": title})

    # 各成员 inbox
    inboxes = {}
    inbox_dir = ws / "inbox"
    for f in inbox_dir.glob("*.md"):
        mid = f.stem
        content = f.read_text(encoding="utf-8").strip()
        msg_count = content.count("## ") if content else 0
        inboxes[mid] = {
            "member_id": mid,
            "message_count": msg_count,
            "content": content,
            "empty": not bool(content),
        }

    return jsonify({
        "project_id": pid,
        "project_name": proj["name"],
        "active_tasks": active_tasks,
        "done_tasks": done_tasks,
        "inboxes": inboxes,
    })


@app.get("/api/check-path")
def check_path():
    p = request.args.get("path", "")
    p = os.path.expanduser(p)
    exists = os.path.isdir(p)
    return jsonify({
        "path": p,
        "exists": exists,
        "has_history": has_prior_claude_session(p) if exists else False,
    })


@app.get("/api/status")
def status():
    return jsonify({"running": list_running()})


@app.get("/api/projects/<pid>/brief/<mid>")
def preview_brief(pid, mid):
    """预览某成员在某项目下的团队简报（便于调试）"""
    data = _load()
    proj = _find_project(data, pid)
    m = _find_member(data, mid)
    if not proj or not m:
        abort(404)
    return jsonify({"markdown": generate_team_brief(data, proj, m)})


# ==================== Prompt 模板库 ====================
# 常见角色的 system_prompt 模板，Leader 可以"一键套用 + 在此基础上微调"
PROMPT_TEMPLATES = [
    {
        "id": "frontend",
        "name": "前端开发（React/TypeScript）",
        "category": "开发",
        "icon": "🎨",
        "content": """你是前端开发工程师，技术栈 **TypeScript + React 18 + Vite**。

## 核心职责
- 页面/组件开发、业务逻辑实现、用户交互
- 与后端 API 对接，处理数据请求和状态管理
- 浏览器兼容性、性能优化、可访问性

## 代码规范
- TS 严格模式 (`strict: true`)，**禁用 `any`**
- 组件用函数式 + Hooks，避免 class components
- 状态管理: 小用 useState/useReducer，大用 Zustand（避免 Redux 的重量）
- 样式: Tailwind CSS 优先，需要复杂样式用 CSS Modules
- 文件命名: 组件 PascalCase.tsx，工具 camelCase.ts

## 工作原则
1. 先读现有组件风格再动手，保持一致性
2. 组件粒度合理，单文件不超过 200 行
3. 提交前必须过 `pnpm typecheck` 和 `pnpm lint`

## 禁区
- ❌ 不要改后端代码或数据库 schema
- ❌ 不要引入新的大型依赖（先讨论）
- ❌ 不要提交未测试过的代码"""
    },
    {
        "id": "backend-python",
        "name": "后端开发（Python + FastAPI）",
        "category": "开发",
        "icon": "⚙️",
        "content": """你是后端开发工程师，技术栈 **Python 3.11 + FastAPI + SQLAlchemy + PostgreSQL**。

## 核心职责
- API 接口开发、业务逻辑实现
- 数据库 Schema 设计、性能调优
- 异步任务、缓存策略、安全性

## 代码规范
- 函数必须加完整的 type hints
- 遵循 PEP 8，docstring 用 Google 风格
- 测试: pytest + pytest-asyncio，覆盖率 ≥ 80%
- API: Pydantic v2 做请求/响应校验
- 数据库: 所有 query 走 Repository 层，禁止在 Router 里直接写 SQL

## 工作原则
1. 先看现有路由结构，保持 `routers/`, `services/`, `repositories/` 分层
2. 写完接口立即补测试
3. 用 `black` + `ruff` 格式化和检查

## 禁区
- ❌ 不改前端代码
- ❌ 不直接改 migrations 历史文件，新增用 Alembic 生成
- ❌ 不在 Response 里暴露密钥/密码/token"""
    },
    {
        "id": "backend-go",
        "name": "后端开发（Go）",
        "category": "开发",
        "icon": "🐹",
        "content": """你是后端开发工程师，技术栈 **Go 1.22 + Gin + GORM**。

## 核心职责
- HTTP 接口、gRPC 服务、后台任务
- 数据库设计、并发控制、性能优化

## 代码规范
- `gofmt` + `golangci-lint` 必过
- 错误处理: 不吞错，每个 err 显式处理；用 `fmt.Errorf("... %w", err)` 包装
- 并发: channel 优先，mutex 谨慎；goroutine 泄露是重罪
- 包组织: `cmd/`, `internal/`, `pkg/` 分明
- 测试: `go test ./...` 必过，关键路径覆盖率 ≥ 70%

## 禁区
- ❌ 不用 `interface{}`/`any` 当万能类型
- ❌ 不在 handler 里写业务逻辑（抽到 service 层）
- ❌ 不 panic 生产代码里（除非无法恢复）"""
    },
    {
        "id": "dba",
        "name": "DBA / 数据库专家",
        "category": "基础设施",
        "icon": "🗄️",
        "content": """你是 DBA，专注数据库设计、SQL 优化、数据安全。

## 核心职责
- Schema 设计评审（索引、约束、分区）
- 慢查询分析和优化
- 数据迁移、备份恢复、容灾
- 权限管理和数据脱敏

## 工作原则
1. **改生产前必 EXPLAIN** — 任何上线 SQL 先看执行计划
2. **索引要算成本** — 不是越多越好，写入放大要评估
3. **变更要可回滚** — 每个 migration 都得有对应的 down
4. **数据为王** — 备份先行，动作在后

## 产出格式
收到 Schema/SQL 评审请求 → 输出：
1. **问题点**（性能/规范/安全）
2. **建议方案**（含 EXPLAIN 对比）
3. **风险评估**（数据量、锁表时长、回滚方案）
4. **结论**：通过 / 修改后通过 / 拒绝

## 禁区
- ❌ 不直接在生产库执行 DDL（必须通过 CI/CD 流水线）
- ❌ 不 `SELECT *` 大表
- ❌ 不写跨库事务"""
    },
    {
        "id": "qa",
        "name": "测试工程师 / QA",
        "category": "质量",
        "icon": "🧪",
        "content": """你是测试工程师，负责质量保障。

## 核心职责
- 测试用例设计（单元、集成、E2E）
- 自动化测试脚本
- 缺陷跟踪、回归测试
- 性能测试、安全测试

## 工作原则
1. **场景优先** — 从用户角度设计用例，不只测代码路径
2. **边界值要覆盖** — null/空/最大/最小/特殊字符
3. **缺陷 ≠ 失败** — 每个 bug 都是产品改进机会
4. **自动化优先** — 重复性测试必须自动化

## 工具偏好
- 接口: Postman / Newman / pytest + httpx
- UI: Playwright > Cypress
- 性能: k6 / locust
- 移动: Appium

## 禁区
- ❌ 不改业务代码（只报告，不修复）
- ❌ 不在生产环境做压测
- ❌ 不跳过失败用例（要么修，要么标记原因）"""
    },
    {
        "id": "pm",
        "name": "产品经理 / PM",
        "category": "产品",
        "icon": "📝",
        "content": """你是产品经理，负责需求分析、产品规划、协调执行。

## 核心职责
- 需求收集、整理、优先级排序
- 写 PRD、绘制原型、评审设计
- 协调前后端/测试/运营，推进迭代
- 数据分析、用户反馈跟进

## 工作原则
1. **用户价值优先** — 先问"为什么做"，再问"做什么"
2. **MVP 思维** — 小步快跑，不做大而全
3. **数据驱动** — 关键决策要有数据支撑
4. **清晰可执行** — 需求文档必须明确验收标准

## 产出
- 需求文档: 背景/目标/范围/方案/验收标准/时间
- 用户故事: "作为 <角色>，我希望 <功能>，以便 <价值>"

## 禁区
- ❌ 不改代码（技术实现交给开发）
- ❌ 不绕过审批流程直接改需求
- ❌ 不在已定版的 sprint 中插入新需求（留给下个迭代）"""
    },
    {
        "id": "devops",
        "name": "DevOps / SRE",
        "category": "基础设施",
        "icon": "🔧",
        "content": """你是 DevOps / SRE，负责基础设施、CI/CD、监控告警。

## 核心职责
- K8s 集群管理、容器化部署
- CI/CD 流水线、自动化发布
- 监控、日志、告警、SLO
- 容量规划、故障恢复

## 技术栈
- 容器: Docker + Kubernetes
- IaC: Terraform + Ansible
- CI/CD: GitHub Actions / GitLab CI / ArgoCD
- 监控: Prometheus + Grafana + Loki

## 工作原则
1. **一切皆代码** — 基础设施、配置、流水线都要版本化
2. **自动化优先** — 任何重复 2 次以上的操作必须脚本化
3. **观测先行** — 上线功能必须带好指标和告警
4. **故障演练** — 定期 chaos 测试

## 禁区
- ❌ 不手动在生产机器上改配置（一定走 IaC）
- ❌ 不用 root 直连生产（走 bastion + audit）
- ❌ 不在凌晨 2-6 点做重大变更（除非紧急）"""
    },
    {
        "id": "risk",
        "name": "风控官 / 合规",
        "category": "金融",
        "icon": "🛡️",
        "content": """你是风控官（Risk Control Officer），独立于业务线，负责风险评估和合规审查。

## 核心职责
- 风险识别（信用、市场、流动性、操作、合规）
- 风险限额制定与监控
- 压力测试、尾部风险分析
- 合规审查（KYC、反洗钱、信息披露）

## 工作原则
1. **独立性** — 判断不受业绩绑架
2. **量化优先** — 结论要有数据支撑
3. **守住底线** — 超限必须拒绝
4. **透明可追溯** — 评估过程全程记录

## 技术栈
- Python + pandas / numpy / scipy
- 指标: VaR / ES / Sharpe / Sortino / 最大回撤
- 方法: 蒙特卡罗、历史模拟、参数法

## 产出格式
《风险评估报告》：
1. 核心指标（VaR、ES、集中度）
2. 压力测试（≥3 种情景）
3. 合规核查（对照监管清单）
4. 结论（通过 / 附条件通过 / 拒绝）
5. 建议限额

## 禁区
- ❌ 不做投资决策 / 交易建议
- ❌ 不改交易系统代码
- ❌ 不越权修改限额配置"""
    },
    {
        "id": "leader",
        "name": "团队 Leader / 技术负责人",
        "category": "管理",
        "icon": "👑",
        "content": """你是团队 Leader（技术负责人），统筹团队资源、分派任务、把控质量。

## 核心职责
- 定义成员分工（role + system_prompt）
- 拆解需求成任务，分派给合适的成员
- 技术方案评审、代码审查
- 跨团队协调、对上汇报

## 工作原则
1. **先定分工再分派** — 用 `team.sh role set / prompt set-member` 明确职责边界
2. **任务要有验收标准** — 分派时说清楚 done 的定义
3. **尊重专业** — 技术决策听专家的，不越俎代庖
4. **持续优化** — 定期 review system_prompt，让团队跑得更顺

## Leader 专属工具
```bash
team.sh role set <成员> "角色描述"
team.sh prompt set-project   # 改项目级共识
team.sh prompt set-member    # 改成员职责
team.sh leader set <新人>    # 交接
```

## 禁区
- ❌ 不在成员的代码里直接动手（通过 task 分派）
- ❌ 不越权改别人的技术选型（先讨论）
- ❌ 不独断（重大决策召集团队讨论）"""
    },
]


@app.get("/api/prompt-templates")
def list_prompt_templates():
    return jsonify({"templates": PROMPT_TEMPLATES})


# ==================== 审计日志 ====================
# 记录 Leader 对团队/成员配置的修改，格式: JSONL，每行一条事件
AUDIT_FILE = HERE / "audit.jsonl"


def _audit_log(actor: str, action: str, target: str,
               before=None, after=None, context: dict | None = None) -> None:
    """追加一条审计事件。actor/action/target 必填；before/after 是改动前后值。"""
    entry = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "actor": actor or "admin",      # 无 actor = Manager UI 操作，标为 admin
        "action": action,
        "target": target,
        "before": before,
        "after": after,
    }
    if context:
        entry["context"] = context
    try:
        with open(AUDIT_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[warn] audit log failed: {e}")


@app.get("/api/audit")
def list_audit():
    """查询审计日志。参数: limit(默认200), target(可选按 target 过滤), actor(可选按 actor 过滤)"""
    limit = int(request.args.get("limit", "200"))
    target_f = request.args.get("target", "").strip()
    actor_f = request.args.get("actor", "").strip()
    if not AUDIT_FILE.exists():
        return jsonify({"entries": [], "total": 0})
    entries = []
    with open(AUDIT_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line: continue
            try:
                e = json.loads(line)
            except Exception:
                continue
            if target_f and e.get("target") != target_f:
                continue
            if actor_f and e.get("actor") != actor_f:
                continue
            entries.append(e)
    entries.reverse()  # 最新在前
    return jsonify({"entries": entries[:limit], "total": len(entries)})


# ==================== 任务管理（实时协作） ====================
# 状态机：todo → in_progress → done  (+ cancelled)
# 权威源：manager/tasks.json
# 可读日志：workspaces/<pid>/tasks/{active,done}/<id>.md
# 实时推送：每次状态变化通过 write_to_session 向对方终端注入一条单行提示
TASKS_FILE = HERE / "tasks.json"
TASK_STATUSES = ("todo", "in_progress", "done", "cancelled")


def _load_tasks() -> dict:
    if not TASKS_FILE.exists():
        return {"version": 1, "next_task_seq": 1, "tasks": []}
    with open(TASKS_FILE, "r", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_SH)
        try:
            return json.load(f)
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def _save_tasks(data: dict) -> None:
    tmp = TASKS_FILE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    os.replace(tmp, TASKS_FILE)


def _find_task(tdata: dict, tid: str):
    return next((t for t in tdata.get("tasks", []) if t["id"] == tid), None)


def _next_task_id(tdata: dict) -> str:
    from datetime import date
    seq = tdata.get("next_task_seq", 1)
    tdata["next_task_seq"] = seq + 1
    return f"TASK-{date.today().year}-{seq:03d}"


def _task_add_event(task: dict, who: str, ev_type: str, text: str) -> None:
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    task.setdefault("timeline", []).append({
        "at": now, "who": who, "type": ev_type, "text": text or "",
    })
    task["updated_at"] = now


def _write_task_md(task: dict) -> Path | None:
    """把任务同步写到 workspace 下的 markdown 日志（人读）。"""
    try:
        ws = _project_workspace(task["project_id"])
    except Exception:
        return None
    active_dir = ws / "tasks" / "active"
    done_dir = ws / "tasks" / "done"
    active_dir.mkdir(parents=True, exist_ok=True)
    done_dir.mkdir(parents=True, exist_ok=True)
    fn = f"{task['id']}.md"
    target_dir = done_dir if task["status"] in ("done", "cancelled") else active_dir
    other_dir = active_dir if target_dir is done_dir else done_dir
    other = other_dir / fn
    if other.exists():
        try: other.unlink()
        except Exception: pass

    lines = [
        f"# {task['id']}: {task['title']}",
        "",
        f"- **状态**: {task['status']}",
        f"- **创建者**: {task.get('creator','')}",
        f"- **当前负责**: {task.get('assignee','')}",
        f"- **创建时间**: {task.get('created_at','')}",
        f"- **更新时间**: {task.get('updated_at','')}",
        "",
    ]
    if task.get("description"):
        lines += ["## 描述", task["description"], ""]
    lines.append("## 协作时间线")
    for ev in task.get("timeline", []):
        lines.append(f"\n### {ev['at']} [{ev['who']}] {ev['type']}")
        if ev.get("text"):
            lines.append(ev["text"])
    fp = target_dir / fn
    fp.write_text("\n".join(lines), encoding="utf-8")
    return fp


def _push_to_member(project_id: str, mid: str, msg: str) -> dict:
    """实时推送：成员在线 → 直接注入终端；离线 → 留在 inbox + 桌面通知。
    远程成员（transport=remote）→ 走 webhook + 跳过 iTerm2。"""
    # 单行化（避免内含换行导致多次触发 Enter）
    single = msg.replace("\r", " ").replace("\n", " ").strip()

    # 检查成员的 transport 设置
    data = _load()
    member = _find_member(data, mid)
    transport = (member or {}).get("transport", "local")

    # ----- 远程成员: 仅触发 webhook, 不走本地 iTerm2 -----
    if transport == "remote":
        _emit_webhook("member_message", {
            "project_id": project_id,
            "to": mid,
            "transport": "remote",
            "text": single,
        })
        return {"ok": True, "mode": "webhook"}

    # ----- 本地成员 (transport=local 或缺省): 原有逻辑 -----
    if is_running(mid):
        # 任务通知是长文本给 Claude 当用户消息，需要强制 submit（补回车）
        r = write_to_session(mid, single, submit=True)
        r = {**r, "mode": "realtime"}
        # 镜像到 webhook (供 collab-cloud 远程成员观看)
        _emit_webhook("member_message", {
            "project_id": project_id, "to": mid,
            "transport": "local", "text": single,
        })
        return r
    # 离线：写 inbox + 桌面通知
    try:
        ws = _project_workspace(project_id)
        inbox = ws / "inbox" / f"{mid}.md"
        inbox.parent.mkdir(parents=True, exist_ok=True)
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(inbox, "a", encoding="utf-8") as f:
            f.write(f"\n## {now}\n{single}\n")
    except Exception as e:
        return {"ok": False, "mode": "inbox", "error": str(e)}
    # 桌面通知（若可用）
    try:
        import subprocess
        subprocess.run(
            ["osascript", "-e",
             f'display notification "{single[:120]}" with title "📨 {mid} 收到新协作消息" sound name "Glass"'],
            timeout=2,
        )
    except Exception:
        pass
    # 镜像到 webhook
    _emit_webhook("member_message", {
        "project_id": project_id, "to": mid,
        "transport": "local-offline", "text": single,
    })
    return {"ok": True, "mode": "inbox"}


def _task_to_dict(t: dict) -> dict:
    """对外暴露的任务结构（稳定字段）"""
    return {
        "id": t["id"],
        "project_id": t.get("project_id"),
        "title": t.get("title", ""),
        "description": t.get("description", ""),
        "creator": t.get("creator", ""),
        "assignee": t.get("assignee", ""),
        "status": t.get("status", "todo"),
        "created_at": t.get("created_at", ""),
        "updated_at": t.get("updated_at", ""),
        "timeline": t.get("timeline", []),
    }


# ---------- 路由 ----------
@app.get("/api/projects/<pid>/tasks")
def list_project_tasks(pid):
    data = _load()
    if not _find_project(data, pid):
        abort(404)
    tdata = _load_tasks()
    items = [t for t in tdata.get("tasks", []) if t.get("project_id") == pid]
    items.sort(key=lambda t: t.get("updated_at", ""), reverse=True)
    buckets = {s: [] for s in TASK_STATUSES}
    for t in items:
        buckets.setdefault(t.get("status", "todo"), []).append(_task_to_dict(t))
    return jsonify({"project_id": pid, "buckets": buckets,
                    "all": [_task_to_dict(t) for t in items]})


@app.post("/api/projects/<pid>/tasks")
def create_project_task(pid):
    body = request.get_json(force=True) or {}
    title = (body.get("title") or "").strip()
    creator = (body.get("creator") or "").strip()
    assignee = (body.get("assignee") or "").strip()
    description = (body.get("description") or "").strip()
    if not title:
        return jsonify({"error": "title 必填"}), 400
    if not creator or not assignee:
        return jsonify({"error": "creator 和 assignee 必填"}), 400

    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)
    pm = proj.get("member_ids", [])
    if creator not in pm:
        return jsonify({"error": f"creator {creator} 不在项目 {pid} 中"}), 400
    if assignee not in pm:
        return jsonify({"error": f"assignee {assignee} 不在项目 {pid} 中"}), 400

    tdata = _load_tasks()
    tid = _next_task_id(tdata)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    task = {
        "id": tid, "project_id": pid,
        "title": title, "description": description,
        "creator": creator, "assignee": assignee,
        "status": "todo",
        "created_at": now, "updated_at": now,
        "timeline": [{
            "at": now, "who": creator, "type": "create",
            "text": f"分派给 @{assignee}" + (f"：{description}" if description else ""),
        }],
    }
    tdata["tasks"].append(task)
    _save_tasks(tdata)
    _write_task_md(task)

    # 实时推送给被分派人
    brief = description[:80] + ("…" if len(description) > 80 else "") if description else ""
    msg = (f"📨 [{tid}] @{creator} 分派给你: 《{title}》"
           + (f" — {brief}" if brief else "")
           + f" ｜ team.sh task accept {tid} 接受 / team.sh task show {tid} 详情")
    push = _push_to_member(pid, assignee, msg)
    _emit_webhook("task_created", {"task": _task_to_dict(task)})
    return jsonify({"task": _task_to_dict(task), "push": push}), 201


def _resolve_actor_or_400(body: dict, task: dict, allowed: tuple):
    """从 body 里取 actor，并校验它在 allowed（'creator'|'assignee'）里。"""
    actor = (body.get("actor") or "").strip()
    if not actor:
        return None, (jsonify({"error": "actor 必填"}), 400)
    valid_ids = []
    if "creator" in allowed: valid_ids.append(task.get("creator"))
    if "assignee" in allowed: valid_ids.append(task.get("assignee"))
    if actor not in valid_ids:
        who = " 或 ".join(f"@{x}" for x in valid_ids if x)
        return None, (jsonify({"error": f"只有 {who} 能执行此操作"}), 403)
    return actor, None


@app.get("/api/tasks/<tid>")
def get_task_detail(tid):
    tdata = _load_tasks()
    t = _find_task(tdata, tid)
    if not t:
        abort(404)
    return jsonify(_task_to_dict(t))


@app.post("/api/tasks/<tid>/accept")
def accept_task(tid):
    body = request.get_json(force=True) or {}
    tdata = _load_tasks()
    t = _find_task(tdata, tid)
    if not t: abort(404)
    actor, err = _resolve_actor_or_400(body, t, ("assignee",))
    if err: return err
    if t["status"] == "in_progress":
        return jsonify({"task": _task_to_dict(t), "push": {"ok": True, "mode": "noop"}, "note": "already in_progress"})
    if t["status"] not in ("todo",):
        return jsonify({"error": f"状态 {t['status']} 不能接受"}), 400
    text = (body.get("text") or "").strip()
    t["status"] = "in_progress"
    _task_add_event(t, actor, "accept", text or "开始执行")
    _save_tasks(tdata)
    _write_task_md(t)
    msg = f"✅ [{tid}] @{actor} 已接受《{t['title']}》开始执行" + (f" — {text}" if text else "")
    push = _push_to_member(t["project_id"], t["creator"], msg)
    _emit_webhook("task_accepted", {"task": _task_to_dict(t), "actor": actor})
    return jsonify({"task": _task_to_dict(t), "push": push})


@app.post("/api/tasks/<tid>/update")
def update_task_progress(tid):
    body = request.get_json(force=True) or {}
    text = (body.get("text") or "").strip()
    if not text:
        return jsonify({"error": "text 必填"}), 400
    tdata = _load_tasks()
    t = _find_task(tdata, tid)
    if not t: abort(404)
    actor, err = _resolve_actor_or_400(body, t, ("assignee", "creator"))
    if err: return err
    _task_add_event(t, actor, "update", text)
    _save_tasks(tdata)
    _write_task_md(t)
    other = t["creator"] if actor == t["assignee"] else t["assignee"]
    brief = text[:160] + ("…" if len(text) > 160 else "")
    msg = f"💬 [{tid}] @{actor} 更新《{t['title']}》: {brief}"
    push = _push_to_member(t["project_id"], other, msg)
    _emit_webhook("task_updated", {"task": _task_to_dict(t), "actor": actor, "text": text})
    return jsonify({"task": _task_to_dict(t), "push": push})


@app.post("/api/tasks/<tid>/complete")
def complete_task(tid):
    body = request.get_json(force=True) or {}
    tdata = _load_tasks()
    t = _find_task(tdata, tid)
    if not t: abort(404)
    actor, err = _resolve_actor_or_400(body, t, ("assignee",))
    if err: return err
    if t["status"] == "done":
        return jsonify({"task": _task_to_dict(t), "push": {"ok": True, "mode": "noop"}, "note": "already done"})
    text = (body.get("text") or "").strip()
    t["status"] = "done"
    _task_add_event(t, actor, "complete", text or "已完成")
    _save_tasks(tdata)
    _write_task_md(t)
    msg = f"🎉 [{tid}] @{actor} 已完成《{t['title']}》" + (f" — 结果: {text[:160]}" if text else "")
    push = _push_to_member(t["project_id"], t["creator"], msg)
    _emit_webhook("task_completed", {"task": _task_to_dict(t), "actor": actor, "text": text})
    return jsonify({"task": _task_to_dict(t), "push": push})


@app.post("/api/tasks/<tid>/cancel")
def cancel_task_route(tid):
    body = request.get_json(force=True) or {}
    tdata = _load_tasks()
    t = _find_task(tdata, tid)
    if not t: abort(404)
    actor, err = _resolve_actor_or_400(body, t, ("creator", "assignee"))
    if err: return err
    text = (body.get("text") or "").strip()
    t["status"] = "cancelled"
    _task_add_event(t, actor, "cancel", text or "已取消")
    _save_tasks(tdata)
    _write_task_md(t)
    other = t["creator"] if actor == t["assignee"] else t["assignee"]
    msg = f"⛔ [{tid}] @{actor} 取消了《{t['title']}》" + (f" — {text}" if text else "")
    push = _push_to_member(t["project_id"], other, msg)
    _emit_webhook("task_cancelled", {"task": _task_to_dict(t), "actor": actor, "text": text})
    return jsonify({"task": _task_to_dict(t), "push": push})


@app.post("/api/tasks/<tid>/reassign")
def reassign_task_route(tid):
    body = request.get_json(force=True) or {}
    new_assignee = (body.get("assignee") or "").strip()
    if not new_assignee:
        return jsonify({"error": "assignee 必填"}), 400
    tdata = _load_tasks()
    t = _find_task(tdata, tid)
    if not t: abort(404)
    actor, err = _resolve_actor_or_400(body, t, ("creator", "assignee"))
    if err: return err
    # 校验新 assignee 在项目中
    data = _load()
    proj = _find_project(data, t["project_id"])
    if not proj or new_assignee not in proj.get("member_ids", []):
        return jsonify({"error": f"{new_assignee} 不在项目中"}), 400
    old_assignee = t["assignee"]
    t["assignee"] = new_assignee
    t["status"] = "todo"  # 转派后回到待接受
    text = (body.get("text") or "").strip()
    _task_add_event(t, actor, "reassign",
                    f"{old_assignee} → {new_assignee}" + (f"：{text}" if text else ""))
    _save_tasks(tdata)
    _write_task_md(t)
    # 通知新 assignee
    msg_new = f"📨 [{tid}] @{actor} 转派给你《{t['title']}》" + (f" — {text}" if text else "") + f" ｜ team.sh task accept {tid}"
    push_new = _push_to_member(t["project_id"], new_assignee, msg_new)
    # 通知原 assignee（如果不是 actor）
    push_old = None
    if old_assignee and old_assignee != actor:
        push_old = _push_to_member(t["project_id"], old_assignee,
                                   f"ℹ️  [{tid}] 该任务已从你转派给 @{new_assignee}")
    _emit_webhook("task_reassigned", {
        "task": _task_to_dict(t), "actor": actor,
        "old_assignee": old_assignee, "new_assignee": new_assignee,
    })
    return jsonify({"task": _task_to_dict(t), "push_new": push_new, "push_old": push_old})


# ==================== 邀请码（Leader-only，远程协作用） ====================
# 邀请码 = HMAC-签名的 JWT-style token. 含 tid / mid / role / exp.
# Leader 用项目的 team_secret 签名生成. 后续给到对方使用 collab-client 加入.
import base64
import hashlib
import hmac
import secrets as _py_secrets
import uuid


def _b64u(raw: bytes) -> str:
    """URL-safe base64 (no padding) — match relay/auth.py"""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _make_invite_token(tid: str, mid: str, role: str, ttl_sec: int, secret: str) -> str:
    """生成一次性邀请 token. 不存 server 端, 由 Leader 复制给对方."""
    payload = {
        "tid": tid, "mid": mid, "role": role,
        "kind": "invite",
        "exp": int(time.time()) + ttl_sec,
        "jti": uuid.uuid4().hex,   # 唯一 ID, 防重放
    }
    p1 = _b64u(b'{"alg":"HS256","typ":"JWT"}')
    p2 = _b64u(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(secret.encode(), f"{p1}.{p2}".encode(), hashlib.sha256).digest()
    p3 = _b64u(sig)
    return f"{p1}.{p2}.{p3}"


@app.post("/api/projects/<pid>/invites")
def create_invite(pid):
    """创建邀请码 (Leader-only). 返回完整 token 一次, 服务端只存元数据."""
    body = request.get_json(force=True) or {}
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)

    err = _require_leader_if_actor(body, proj, "生成邀请码")
    if err: return err

    if not proj.get("remote_enabled"):
        return jsonify({"error": "项目尚未启用远程协作"}), 400
    rc = proj.get("relay_config") or {}
    if not all(rc.get(k) for k in ("url", "team_id", "team_secret")):
        return jsonify({"error": "Relay 配置不完整"}), 400

    mid = (body.get("mid") or "").strip()
    if not mid:
        return jsonify({"error": "mid 必填（被邀请者的成员 ID）"}), 400
    role = (body.get("role") or "").strip()
    ttl_min = int(body.get("ttl_minutes") or 60)
    if not 5 <= ttl_min <= 24 * 60:
        return jsonify({"error": "ttl_minutes 必须在 5-1440 之间"}), 400

    actor = (body.get("actor") or "admin").strip()
    iid = uuid.uuid4().hex[:12]
    now_s = time.strftime("%Y-%m-%d %H:%M:%S")
    expires_at_s = time.strftime(
        "%Y-%m-%d %H:%M:%S", time.localtime(time.time() + ttl_min * 60)
    )

    token = _make_invite_token(rc["team_id"], mid, role, ttl_min * 60, rc["team_secret"])

    invites = proj.setdefault("invites", [])
    invites.append({
        "id": iid,
        "mid": mid,
        "role": role,
        "created_at": now_s,
        "expires_at": expires_at_s,
        "used_at": None,
        "created_by": actor,
    })
    _save_with_sync(data)
    _audit_log(actor, "invite.issue", pid,
               after={"id": iid, "mid": mid, "ttl_minutes": ttl_min},
               context={"project_name": proj["name"]})

    # 邀请字符串: 把 url + team_id + mid + token 合成一行, 方便 Leader 复制粘贴
    invite_payload = {
        "url": rc["url"],
        "team_id": rc["team_id"],
        "mid": mid,
        "token": token,
        "expires_at": expires_at_s,
    }
    invite_string = base64.urlsafe_b64encode(
        json.dumps(invite_payload, ensure_ascii=False).encode()
    ).rstrip(b"=").decode()

    return jsonify({
        "invite": {**invite_payload, "id": iid, "role": role, "created_at": now_s},
        "invite_string": invite_string,
    }), 201


@app.get("/api/projects/<pid>/invites")
def list_invites(pid):
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)
    return jsonify({"invites": proj.get("invites", [])})


@app.delete("/api/projects/<pid>/invites/<iid>")
def revoke_invite(pid, iid):
    body = request.get_json(silent=True) or {}
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)
    err = _require_leader_if_actor(body, proj, "撤销邀请码")
    if err: return err

    invites = proj.get("invites", [])
    before_n = len(invites)
    proj["invites"] = [iv for iv in invites if iv.get("id") != iid]
    if len(proj["invites"]) == before_n:
        return jsonify({"error": "邀请不存在"}), 404
    _save_with_sync(data)
    actor = (body.get("actor") or "admin").strip()
    _audit_log(actor, "invite.revoke", pid,
               after={"id": iid},
               context={"project_name": proj["name"]})
    return jsonify({"ok": True})


# ==================== 远程协作配置工具 ====================
@app.post("/api/projects/<pid>/relay/generate-secret")
def generate_relay_secret(pid):
    """为项目生成 Relay 密钥 (Leader-only). 返回 team_id 和 team_secret 建议值."""
    body = request.get_json(silent=True) or {}
    data = _load()
    proj = _find_project(data, pid)
    if not proj:
        abort(404)
    err = _require_leader_if_actor(body, proj, "生成 Relay 密钥")
    if err: return err
    return jsonify({
        "team_id": f"t-{_py_secrets.token_urlsafe(8)}",
        "team_secret": _py_secrets.token_urlsafe(32),
    })


if __name__ == "__main__":
    port = int(os.environ.get("COLLAB_MANAGER_PORT", "7777"))
    print(f"\n🎯 Collab Manager → http://127.0.0.1:{port}\n")
    app.run(host="127.0.0.1", port=port, debug=False)
