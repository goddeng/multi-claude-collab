"""
iTerm2 会话控制
- 识别机制: 状态文件 .running.json 存 {member_id: {window_id, ...}}
  每次查询时向 iTerm2 要一次"当前所有 window id"，剔除掉已关掉的 stale 条目
- 不再依赖 session name 里的 tag（Claude 启动后可能覆盖标题）
- claude 历史会话目录尊重 CLAUDE_CONFIG_DIR 环境变量（portable 安装用）
"""
import subprocess
import shlex
import os
import json
import base64
import fcntl
import time
from pathlib import Path


TAG_PREFIX = "collab"   # 仅用于窗口名的装饰，不再作为识别依据

HERE = Path(__file__).resolve().parent
RUNNING_STATE_FILE = HERE / ".running.json"


# ==================== 基础工具 ====================
def _run_osascript(script: str) -> tuple[int, str, str]:
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def make_tag(member_id: str) -> str:
    return f"[{TAG_PREFIX}:{member_id}]"


def make_badge_prefix(badge_text: str) -> str:
    """生成 shell 前缀：设置 iTerm2 badge 水印"""
    if not badge_text:
        return ""
    b64 = base64.b64encode(badge_text.encode("utf-8")).decode("ascii")
    return f"printf '\\033]1337;SetBadgeFormat=%s\\a' {shlex.quote(b64)} && "


# ==================== claude 历史会话检测 ====================
def _claude_config_dir() -> str:
    """尊重 portable 安装的 CLAUDE_CONFIG_DIR；回退到默认 ~/.claude"""
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")


def has_prior_claude_session(project_path: str) -> bool:
    if not project_path:
        return False
    p = os.path.abspath(os.path.expanduser(project_path)).rstrip("/")
    escaped = p.replace("/", "-")
    d = os.path.join(_claude_config_dir(), "projects", escaped)
    if not os.path.isdir(d):
        return False
    try:
        return any(f.endswith(".jsonl") for f in os.listdir(d))
    except OSError:
        return False


# ==================== 状态文件（会话识别） ====================
def _load_state() -> dict:
    if not RUNNING_STATE_FILE.exists():
        return {}
    try:
        with open(RUNNING_STATE_FILE) as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_SH)
            try:
                return json.load(f)
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    tmp = RUNNING_STATE_FILE.with_suffix(".json.tmp")
    with open(tmp, "w") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            json.dump(state, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    os.replace(tmp, RUNNING_STATE_FILE)


def _live_window_ids() -> set[str]:
    """一次 osascript 拿到所有 iTerm2 window id"""
    script = '''
set acc to ""
tell application "iTerm"
    repeat with w in (every window)
        try
            set acc to acc & (id of w as text) & linefeed
        end try
    end repeat
end tell
return acc
'''
    rc, out, err = _run_osascript(script)
    if rc != 0:
        return set()
    return {line.strip() for line in out.splitlines() if line.strip()}


def _live_session_ids() -> set[str]:
    """拿到所有 iTerm2 session id（含所有 window 里所有 tab 的所有 session）"""
    script = '''
set acc to ""
tell application "iTerm"
    repeat with w in (every window)
        try
            repeat with t in tabs of w
                try
                    repeat with s in sessions of t
                        set acc to acc & (id of s as text) & linefeed
                    end repeat
                end try
            end repeat
        end try
    end repeat
end tell
return acc
'''
    rc, out, err = _run_osascript(script)
    if rc != 0:
        return set()
    return {line.strip() for line in out.splitlines() if line.strip()}


def _reconcile() -> dict:
    """清理已不存在的 session，返回最新 state
    优先用 session_id 匹配（tab 模式），回退用 window_id（老窗口模式）"""
    state = _load_state()
    if not state:
        return state
    live_sessions = _live_session_ids()
    live_windows = _live_window_ids()
    cleaned = {}
    for mid, info in state.items():
        sid = str(info.get("session_id", ""))
        wid = str(info.get("window_id", ""))
        alive = (sid and sid in live_sessions) or (not sid and wid and wid in live_windows)
        if alive:
            cleaned[mid] = info
    if len(cleaned) != len(state):
        _save_state(cleaned)
    return cleaned


# ==================== 对外 API ====================
def list_running() -> list[dict]:
    state = _reconcile()
    return [
        {
            "member_id": mid,
            "member_name": info.get("member_name", ""),
            "window_id": info.get("window_id"),
            "launched_at": info.get("launched_at"),
        }
        for mid, info in state.items()
    ]


def is_running(member_id: str) -> bool:
    state = _reconcile()
    return member_id in state


def running_member_ids() -> set[str]:
    return set(_reconcile().keys())


def build_launch_command(
    project_path: str,
    launch_command: str = "claude",
    badge: str = "",
    env_prefix: str = "",
) -> str:
    """拼装 "printf badge && cd path && <env exports> && <launch_command>"
    - 如果有历史会话，在 claude 命令里插入 --continue（紧跟 claude 后面，优先级最高）
    - env_prefix 形如 "export FOO=bar && " 会被插到 cd 之后、claude 之前
    """
    path_q = shlex.quote(os.path.expanduser(project_path))
    badge_pfx = make_badge_prefix(badge)
    final_cmd = launch_command
    if has_prior_claude_session(project_path):
        # --continue 可能因会话损坏而失败，加 fallback
        if " " in launch_command:
            head, rest = launch_command.split(" ", 1)
            continue_cmd = f"{head} --continue {rest}"
        else:
            continue_cmd = f"{launch_command} --continue"
        final_cmd = f"{continue_cmd} || {launch_command}"
    return f"{badge_pfx}cd {path_q} && {env_prefix}{final_cmd}"


def _find_collab_window_id(project_id: str = "") -> str:
    """找到同一个项目（团队）的存活窗口 ID，只在同团队内复用窗口。
    不同团队各自开独立窗口。"""
    state = _reconcile()
    live = _live_window_ids()
    for mid, info in state.items():
        wid = str(info.get("window_id", ""))
        pid = info.get("project_id", "")
        # 只复用同团队的窗口
        if project_id and pid and pid != project_id:
            continue
        if wid and wid in live:
            return wid
    return ""


# ==================== 批量分屏布局 ====================
def open_sessions_batch(
    session_specs: list[dict],
    rows: int = 0,
    cols: int = 0,
    iterm_profile: str = "",
    project_id: str = "",
) -> dict:
    """一次性启动多个成员，同窗口内 R×C 分屏布局
    每个 spec: {member_id, member_name, project_path, launch_command, badge, env_prefix}
    rows/cols: 行×列 (若为 0 则自动推断)
    project_id: 团队ID，不同团队各自独立窗口
    成员按 左→右、上→下 填入格子：
      idx=0 → (0,0), idx=1 → (0,1), ... idx=cols → (1,0), ...
    返回: {"ok":True, "window_id":W, "sessions":[{member_id,session_id}, ...]}
    """
    n = len(session_specs)
    if n == 0:
        return {"ok": True, "window_id": "", "sessions": []}

    # 自动推断行列
    if rows <= 0 or cols <= 0:
        import math
        cols = math.ceil(math.sqrt(n))
        rows = math.ceil(n / cols)

    def _cmd_for(spec):
        return build_launch_command(
            spec["project_path"],
            spec.get("launch_command", "claude"),
            badge=spec.get("badge", ""),
            env_prefix=spec.get("env_prefix", ""),
        )

    def _name_for(spec):
        return f"{make_tag(spec['member_id'])} {spec['member_name']}"

    def _esc(s):
        return s.replace('\\', '\\\\').replace('"', '\\"')

    configs = []
    for spec in session_specs:
        configs.append({
            "mid": spec["member_id"],
            "name_esc": _esc(_name_for(spec)),
            "cmd_esc": _esc(_cmd_for(spec)),
        })

    prof = f' with profile "{iterm_profile}"' if iterm_profile else " with default profile"

    def _setup(var, cfg):
        return (
            f'    tell {var}\n'
            f'        set name to "{cfg["name_esc"]}"\n'
            f'        write text "{cfg["cmd_esc"]}"\n'
            f'    end tell\n'
        )

    def _var(r, c):
        return f's_{r}_{c}'

    lines = ['tell application "iTerm"', '    activate',
             f'    set newWin to (create window{prof})',
             f'    set {_var(0,0)} to current session of newWin']
    lines.append(_setup(_var(0, 0), configs[0]))

    # 第一行：创建列（垂直分割）
    for c in range(1, cols):
        prev = _var(0, c - 1)
        cur = _var(0, c)
        idx = c
        lines.append(f'    tell {prev} to set {cur} to (split vertically{prof})')
        if idx < n:
            lines.append(_setup(cur, configs[idx]))

    # 后续行：每列从上一行分出（水平分割）
    for r in range(1, rows):
        for c in range(0, cols):
            idx = r * cols + c
            if idx >= n:
                break
            parent = _var(r - 1, c)
            cur = _var(r, c)
            lines.append(f'    tell {parent} to select')
            lines.append(f'    tell {parent} to set {cur} to (split horizontally{prof})')
            lines.append(_setup(cur, configs[idx]))

    # 返回所有 session id (按 flat index 顺序) + window id
    all_vars = []
    for r in range(rows):
        for c in range(cols):
            idx = r * cols + c
            if idx < n:
                all_vars.append(_var(r, c))
    id_concat = ' & "|" & '.join(f'(id of {v} as text)' for v in all_vars)
    lines.append(f'    return {id_concat} & "||" & (id of newWin as text)')
    lines.append('end tell')

    script = "\n".join(lines)

    rc, out, err = _run_osascript(script)
    if rc != 0:
        return {"ok": False, "error": err or "osascript 失败"}

    parts = out.strip().split("||")
    if len(parts) != 2:
        return {"ok": False, "error": f"osascript 返回格式错误: {out!r}"}
    sids = parts[0].split("|")
    wid = parts[1]
    if len(sids) != n:
        return {"ok": False, "error": f"期望 {n} 个 session id，拿到 {len(sids)}"}

    state = _load_state()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    sessions_out = []
    for sid, spec in zip(sids, session_specs):
        mid = spec["member_id"]
        state[mid] = {
            "window_id": wid,
            "session_id": sid,
            "member_name": spec["member_name"],
            "project_path": spec["project_path"],
            "project_id": project_id,
            "launched_at": now,
            "reused_window": False,
        }
        sessions_out.append({"member_id": mid, "session_id": sid})
    _save_state(state)

    return {"ok": True, "window_id": wid, "sessions": sessions_out}


def open_session(
    member_id: str,
    member_name: str,
    project_path: str,
    launch_command: str = "claude",
    iterm_profile: str = "",
    badge: str = "",
    env_prefix: str = "",
    project_id: str = "",
) -> dict:
    """启动成员：
    - 若同团队已有窗口 → 在该窗口里新建 Tab
    - 否则 → 新开窗口
    不同团队各自独立窗口，不会合并。
    """
    tag = make_tag(member_id)
    session_name = f"{tag} {member_name}"
    cmd = build_launch_command(project_path, launch_command, badge=badge, env_prefix=env_prefix)

    name_esc = session_name.replace('\\', '\\\\').replace('"', '\\"')
    cmd_esc = cmd.replace('\\', '\\\\').replace('"', '\\"')

    host_wid = _find_collab_window_id(project_id=project_id)
    profile_clause = ""
    if iterm_profile:
        profile_esc = iterm_profile.replace('"', '\\"')
        profile_clause = f' with profile "{profile_esc}"'
    else:
        profile_clause = " with default profile"

    if host_wid:
        # 在已有 collab 窗口里加 Tab
        script = f'''
tell application "iTerm"
    activate
    set hostWin to (first window whose id is {host_wid})
    tell hostWin
        set newTab to (create tab{profile_clause})
    end tell
    tell current session of newTab
        set name to "{name_esc}"
        write text "{cmd_esc}"
        set sid to id of it as text
    end tell
    return sid & "|" & (id of hostWin as text)
end tell
'''
    else:
        # 新开窗口（第一个成员）
        script = f'''
tell application "iTerm"
    activate
    set newWindow to (create window{profile_clause})
    tell current session of newWindow
        set name to "{name_esc}"
        write text "{cmd_esc}"
        set sid to id of it as text
    end tell
    return sid & "|" & (id of newWindow as text)
end tell
'''
    rc, out, err = _run_osascript(script)
    if rc != 0:
        return {"ok": False, "error": err or "osascript 失败"}
    parts = out.strip().split("|")
    if len(parts) != 2:
        return {"ok": False, "error": f"osascript 返回格式错误: {out!r}"}
    session_id, window_id = parts

    # 写状态
    state = _load_state()
    state[member_id] = {
        "window_id": window_id,
        "session_id": session_id,
        "member_name": member_name,
        "project_path": project_path,
        "project_id": project_id,
        "launched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "reused_window": bool(host_wid),
    }
    _save_state(state)

    return {
        "ok": True,
        "window_id": window_id,
        "session_id": session_id,
        "tag": tag,
        "cmd": cmd,
        "reused_window": bool(host_wid),
    }


def close_session(member_id: str, graceful: bool = True) -> dict:
    """关闭某个成员：
    - 优先按 session_id 关（只关该 Tab；若是该窗口最后一个 Tab，iTerm2 自动关窗）
    - 回退按 window_id 关（兼容老数据）
    graceful=True: 先给 claude 发 /exit 让其落盘配置/会话，1.2s 后再关
    """
    state = _load_state()
    info = state.get(member_id)
    closed = 0
    if info:
        sid = str(info.get("session_id", ""))
        wid = str(info.get("window_id", ""))

        # 第一步：发 /exit 让 claude 落盘
        if graceful and (sid or wid):
            target_clause = f'if (id of s as text) is "{sid}" then' if sid else f'if (id of w as text) is "{wid}" then'
            if sid:
                exit_script = f'''
tell application "iTerm"
    repeat with w in (every window)
        try
            repeat with t in tabs of w
                repeat with s in sessions of t
                    if (id of s as text) is "{sid}" then
                        tell s to write text "/exit"
                    end if
                end repeat
            end repeat
        end try
    end repeat
end tell
'''
            else:
                exit_script = f'''
tell application "iTerm"
    repeat with w in (every window)
        try
            if (id of w as text) is "{wid}" then
                tell current session of w to write text "/exit"
            end if
        end try
    end repeat
end tell
'''
            _run_osascript(exit_script)
            time.sleep(1.2)

        # 第二步：真正关闭
        if sid:
            close_script = f'''
set n to 0
tell application "iTerm"
    repeat with w in (every window)
        try
            repeat with t in tabs of w
                repeat with s in sessions of t
                    if (id of s as text) is "{sid}" then
                        close s
                        set n to n + 1
                    end if
                end repeat
            end repeat
        end try
    end repeat
end tell
return n as text
'''
        else:
            close_script = f'''
set n to 0
tell application "iTerm"
    set L to {{}}
    repeat with w in (every window)
        try
            if (id of w as text) is "{wid}" then
                set end of L to w
            end if
        end try
    end repeat
    repeat with w in L
        try
            close w
            set n to n + 1
        end try
    end repeat
end tell
return n as text
'''
        rc, out, err = _run_osascript(close_script)
        try:
            closed = int(out)
        except ValueError:
            closed = 0
        state.pop(member_id, None)
        _save_state(state)
    return {"ok": True, "closed": closed}


def write_to_session(member_id: str, text: str, submit: bool = False) -> dict:
    """向某个成员的 iTerm2 session 发送文本（相当于用户在终端里打字 + Enter）。

    submit=False（默认，兼容老行为）:
      - 一次 write text 发文本 + 一个换行（适合 /exit、/loop 等短 slash 命令）
    submit=True:
      - 先 write text 发文本 + 一个换行
      - 等 0.15s 后再 write text "" 补一个额外回车，强制 Claude 提交
      - 用于给 Claude 发"用户消息"（任务通知、长文本等），否则 Claude 的粘贴缓冲
        会把 Enter 当成多行输入里的换行而不是提交
    """
    state = _load_state()
    info = state.get(member_id)
    if not info:
        return {"ok": False, "error": f"成员 {member_id} 不在运行中"}
    sid = info.get("session_id", "")
    wid = info.get("window_id", "")
    text_esc = text.replace('\\', '\\\\').replace('"', '\\"')

    # 两步：1) 写文本 2) 等 0.15s 让 Claude 收完（避免粘贴缓冲吃掉回车） 3) 再补一个空回车触发 submit
    # 对于需要 submit 的长文本（如任务通知）特别关键
    extra_submit = (
        '\n        delay 0.15\n'
        f'        tell s to write text ""\n'
    ) if submit else ""
    extra_submit_alt = (
        '\n        delay 0.15\n'
        f'        tell current session of w to write text ""\n'
    ) if submit else ""

    if sid:
        script = f'''
tell application "iTerm"
    repeat with w in (every window)
        try
            repeat with t in tabs of w
                repeat with s in sessions of t
                    if (id of s as text) is "{sid}" then
                        tell s to write text "{text_esc}"{extra_submit}
                        return "ok"
                    end if
                end repeat
            end repeat
        end try
    end repeat
    return "not_found"
end tell
'''
    else:
        script = f'''
tell application "iTerm"
    repeat with w in (every window)
        try
            if (id of w as text) is "{wid}" then
                tell current session of w to write text "{text_esc}"{extra_submit_alt}
                return "ok"
            end if
        end try
    end repeat
    return "not_found"
end tell
'''
    rc, out, err = _run_osascript(script)
    if rc != 0:
        return {"ok": False, "error": err}
    return {"ok": out.strip() == "ok", "result": out.strip()}


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "list":
        print(json.dumps(list_running(), ensure_ascii=False, indent=2))
    elif len(sys.argv) > 1 and sys.argv[1] == "debug":
        print("CLAUDE_CONFIG_DIR:", _claude_config_dir())
        print("Live window ids:", _live_window_ids())
        print("State file:", RUNNING_STATE_FILE)
        print("State:", json.dumps(_load_state(), ensure_ascii=False, indent=2))
    else:
        print("Usage: python3 session_mgr.py [list|debug]")
