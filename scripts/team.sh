#!/bin/bash
# 团队协作脚本 - 管理成员、任务、消息
# 用法: team.sh <command> [args...]

# 工作区路径：优先从环境变量读（Manager 启动时注入），回退到全局
COLLAB_DIR="${COLLAB_WORKSPACE:-$HOME/Object/collab}"
MEMBERS_FILE="$COLLAB_DIR/members.json"
TASKS_DIR="$COLLAB_DIR/tasks/active"
DONE_DIR="$COLLAB_DIR/tasks/done"
INBOX_DIR="$COLLAB_DIR/inbox"

# Manager HTTP API（实时协作用）
MANAGER_URL="${COLLAB_MANAGER_URL:-http://127.0.0.1:7777}"
PROJECT_ID="${COLLAB_PROJECT_ID:-}"

# 如果 PROJECT_ID 没注入，但 COLLAB_WORKSPACE 形如 .../workspaces/<pid>/，
# 从路径反推出 project_id（兼容老会话：Manager 升级前启动的 Tab 没有 PROJECT_ID）
if [[ -z "$PROJECT_ID" && -n "$COLLAB_WORKSPACE" ]]; then
  _ws_parent=$(dirname "$COLLAB_WORKSPACE" 2>/dev/null)
  if [[ "$(basename "$_ws_parent" 2>/dev/null)" == "workspaces" ]]; then
    PROJECT_ID=$(basename "$COLLAB_WORKSPACE")
  fi
fi

# 颜色
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
BLUE='\033[0;34m'; CYAN='\033[0;36m'; NC='\033[0m'

# 调 Manager API（需要 curl + jq，缺则回退到文件模式）
# 用法: _api <METHOD> <path> [<json_body>]
_api() {
  local method="$1" path="$2" body="${3:-}"
  if ! command -v curl >/dev/null 2>&1; then return 127; fi
  if [[ -n "$body" ]]; then
    curl -sS --max-time 5 -X "$method" -H "Content-Type: application/json" \
      -d "$body" "${MANAGER_URL}${path}"
  else
    curl -sS --max-time 5 -X "$method" "${MANAGER_URL}${path}"
  fi
}

# Manager 是否可达
_manager_alive() {
  curl -sS --max-time 2 "${MANAGER_URL}/api/status" >/dev/null 2>&1
}

# 把任意字符串安全地塞进 JSON 字符串字段
_json_str() {
  python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))' <<<"$1"
}

# 会话身份来源优先级（从高到低）:
#   1. $COLLAB_MEMBER_ID  - Manager 启动时注入的环境变量
#   2. $PWD 匹配 members.json 里的 project_path - 按当前工作目录自动识别
#   3. $COLLAB_DIR/.whoami - 全局回退（旧行为；仅当你手动 `whoami <id>` 才写）

usage() {
cat <<'USAGE'
团队协作命令:

身份管理:
  team.sh whoami <id>           # 设置当前会话身份
  team.sh members               # 列出所有成员
  team.sh add-member <id> <name> <project_path> <role>
  team.sh remove-member <id>

⭐ 实时任务（推荐，经 Manager 实时推送到对方终端）:
  team.sh task new <assignee> <title> [description]
                                # 创建并分派任务（→ 实时推送给 assignee）
  team.sh task list             # 列出本项目任务（按状态分组）
  team.sh task show <id>        # 查看任务详情与时间线
  team.sh task accept <id> [note]     # 接受任务 (todo → in_progress) → 通知创建者
  team.sh task update <id> <msg>      # 进度汇报 → 实时推送给对方
  team.sh task done <id> [result]     # 标记完成 → 通知创建者
  team.sh task cancel <id> [reason]   # 取消任务
  team.sh task reassign <id> <new_assignee> [msg]  # 转派

📬 旧版（文件模式，兼容保留；若 Manager 离线会自动回退）:
  team.sh task assign <id> <to_member> <message>   # 在现有任务上协作请求
  team.sh task message <id> <message>              # 在任务下留言

👑 Leader 管理（团队负责人专用 — 配置成员分工）:
  team.sh leader show                    # 查看当前项目的 Leader
  team.sh leader claim                   # 自认为 Leader（仅无 Leader 时）
  team.sh leader set <new_leader_id>     # 转让 Leader（仅现任可用）
  team.sh role show <member_id>          # 查看成员角色
  team.sh role set <member_id> <role>    # 设置成员角色 (Leader only)
  team.sh prompt show-project
  team.sh prompt set-project             # 编辑项目级 system_prompt (Leader only，stdin 读)
  team.sh prompt show-member <member_id>
  team.sh prompt set-member <member_id>  # 编辑成员 system_prompt (Leader only，stdin 读)

收件箱:
  team.sh inbox                 # 查看自己的收件箱
  team.sh inbox-clear           # 清空已读消息（备份到 log/）
USAGE
}

# 获取当前身份（按 env / PWD / 全局文件 三级回退）
get_whoami() {
  # 1. Manager 启动时注入的环境变量
  if [[ -n "$COLLAB_MEMBER_ID" ]]; then
    echo "$COLLAB_MEMBER_ID"
    return
  fi
  # 2. 按当前工作目录匹配 members.json 里的 project_path
  local pwd_id
  pwd_id=$(MEMBERS_FILE="$MEMBERS_FILE" python3 -c '
import json, os, sys
mf = os.environ.get("MEMBERS_FILE", "")
try:
    d = json.load(open(mf))
except Exception:
    sys.exit(0)
cwd = os.path.realpath(os.getcwd())
for m in d.get("members", []):
    mp = os.path.realpath(os.path.expanduser(m.get("project_path", "")))
    if mp and mp == cwd:
        print(m["id"])
        break
' 2>/dev/null)
  if [[ -n "$pwd_id" ]]; then
    echo "$pwd_id"
    return
  fi
  # 3. 全局回退
  if [[ -f "$COLLAB_DIR/.whoami" ]]; then cat "$COLLAB_DIR/.whoami"; return; fi
  echo ""
}

require_whoami() {
  local me=$(get_whoami)
  if [[ -z "$me" ]]; then
    echo -e "${RED}❌ 当前会话未设置身份。先运行: team.sh whoami <id>${NC}" >&2
    exit 1
  fi
  echo "$me"
}

cmd_whoami() {
  local id="$1"
  if [[ -z "$id" ]]; then
    local cur=$(get_whoami)
    if [[ -n "$cur" ]]; then echo -e "当前身份: ${GREEN}$cur${NC}"; else echo "未设置身份"; fi
    return
  fi
  # 校验 id 是否在 members.json
  if ! python3 -c "import json,sys; m=json.load(open('$MEMBERS_FILE')); sys.exit(0 if any(x['id']=='$id' for x in m['members']) else 1)"; then
    echo -e "${RED}❌ 成员 '$id' 不存在。先用 add-member 创建。${NC}" >&2
    exit 1
  fi
  echo "$id" > "$COLLAB_DIR/.whoami"
  echo -e "${GREEN}✅ 当前会话身份设为: $id${NC}"
}

cmd_members() {
  echo -e "${CYAN}=== 团队成员 ===${NC}"
  python3 <<PY
import json
m = json.load(open('$MEMBERS_FILE'))
for x in m['members']:
    print(f"  [{x['id']:<8}] {x['name']:<20} | {x['role']}")
    print(f"           路径: {x['project_path']}")
    print(f"           技能: {', '.join(x.get('skills', []))}")
    print()
PY
}

cmd_add_member() {
  local id="$1" name="$2" path="$3" role="$4"
  if [[ -z "$id" || -z "$name" || -z "$path" || -z "$role" ]]; then
    echo "用法: team.sh add-member <id> <name> <project_path> <role>"; exit 1
  fi
  python3 <<PY
import json
m = json.load(open('$MEMBERS_FILE'))
if any(x['id']=='$id' for x in m['members']):
    print(f"❌ 成员 '$id' 已存在"); exit(1)
m['members'].append({
    "id": "$id", "name": "$name", "project_path": "$path",
    "role": "$role", "skills": [], "added_at": "$(date +%Y-%m-%d)"
})
json.dump(m, open('$MEMBERS_FILE','w'), ensure_ascii=False, indent=2)
print(f"✅ 已添加成员: $id ($name)")
PY
  # 创建对应的 inbox 文件
  touch "$INBOX_DIR/$id.md"
}

cmd_remove_member() {
  local id="$1"
  python3 <<PY
import json
m = json.load(open('$MEMBERS_FILE'))
m['members'] = [x for x in m['members'] if x['id']!='$id']
json.dump(m, open('$MEMBERS_FILE','w'), ensure_ascii=False, indent=2)
print(f"✅ 已移除成员: $id")
PY
}

cmd_task() {
  local sub="$1"; shift
  case "$sub" in
    new)      task_new "$@" ;;                       # 新：new <assignee> <title> [desc]
    list)     task_list ;;
    show)     task_show "$1" ;;
    accept)   task_accept "$1" "${@:2}" ;;           # 新
    update)   task_update "$1" "${@:2}" ;;           # 新
    done)     task_done_v2 "$1" "${@:2}" ;;          # 新：支持 [result]
    cancel)   task_cancel "$1" "${@:2}" ;;           # 新
    reassign) task_reassign "$1" "$2" "${@:3}" ;;    # 新
    assign)   task_assign "$1" "$2" "${@:3}" ;;      # 老
    message)  task_message "$1" "${@:2}" ;;          # 老
    *)        echo "未知 task 子命令: $sub"; usage; exit 1 ;;
  esac
}

next_task_id() {
  python3 <<PY
import json
m = json.load(open('$MEMBERS_FILE'))
seq = m.get('next_task_seq', 1)
m['next_task_seq'] = seq + 1
json.dump(m, open('$MEMBERS_FILE','w'), ensure_ascii=False, indent=2)
from datetime import date
print(f"TASK-{date.today().year}-{seq:03d}")
PY
}

# ----- API 模式辅助：检查 Manager 是否可用 -----
_need_api() {
  if [[ -z "$PROJECT_ID" ]]; then
    echo -e "${YELLOW}⚠️  未检测到 COLLAB_PROJECT_ID（你在 Manager 外启动？）${NC}" >&2
    return 1
  fi
  if ! _manager_alive; then
    echo -e "${YELLOW}⚠️  Manager 不可达 ($MANAGER_URL)${NC}" >&2
    return 1
  fi
  return 0
}

# 打印 API 返回的 push 信息（在线/离线）
_print_push() {
  local json="$1"
  local mode=$(echo "$json" | python3 -c 'import json,sys;d=json.load(sys.stdin);p=d.get("push") or d.get("push_new") or {};print(p.get("mode",""))' 2>/dev/null)
  case "$mode" in
    realtime) echo -e "  ${GREEN}↪ 已实时推送到对方终端${NC}" ;;
    inbox)    echo -e "  ${CYAN}↪ 对方离线，已写入收件箱 + 桌面通知${NC}" ;;
    noop)     echo -e "  ${YELLOW}↪ 状态未变${NC}" ;;
  esac
}

# API 模式创建 + 分派任务
task_new() {
  local me=$(require_whoami)
  local assignee="$1"; shift || true
  local title="$1"; shift || true
  local description="$*"

  # 新语法（推荐）: new <assignee> <title> [desc]
  if [[ -n "$assignee" && -n "$title" ]] && _need_api 2>/dev/null; then
    local body
    body=$(T_TITLE="$title" T_DESC="$description" T_CREATOR="$me" T_ASSIGNEE="$assignee" \
      python3 -c 'import json,os; print(json.dumps({"title":os.environ["T_TITLE"],"description":os.environ["T_DESC"],"creator":os.environ["T_CREATOR"],"assignee":os.environ["T_ASSIGNEE"]}))')
    local resp
    resp=$(_api POST "/api/projects/$PROJECT_ID/tasks" "$body")
    local tid=$(echo "$resp" | python3 -c 'import json,sys; d=json.load(sys.stdin); print((d.get("task") or {}).get("id",""))' 2>/dev/null)
    local err=$(echo "$resp" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("error",""))' 2>/dev/null)
    if [[ -n "$tid" ]]; then
      echo -e "${GREEN}✅ 已创建并分派: $tid${NC}  @$assignee ← $title"
      _print_push "$resp"
    else
      echo -e "${RED}❌ 创建失败${NC}: ${err:-$resp}"; exit 1
    fi
    return
  fi

  # 旧语法/回退：new <title>（自己的任务，文件模式）
  if [[ -z "$assignee" && -z "$title" ]]; then
    echo "用法: task new <assignee> <title> [description]"
    echo "     或 task new <title>  （旧模式：自己的任务，仅写文件）"
    exit 1
  fi
  # 把未解析完的参数视为 legacy 单 title
  local legacy_title="$assignee $title $description"
  legacy_title="${legacy_title## }"; legacy_title="${legacy_title%% }"
  local tid=$(next_task_id)
  local now=$(date '+%Y-%m-%d %H:%M:%S')
  cat > "$TASKS_DIR/$tid.md" <<EOF
# $tid: $legacy_title

- **状态**: open
- **创建者**: $me
- **当前负责**: $me
- **创建时间**: $now
- **更新时间**: $now

## 协作时间线

### $now [$me] 创建
$legacy_title
EOF
  echo -e "${GREEN}✅ 已创建任务（文件模式）: $tid${NC}"
  echo "文件: $TASKS_DIR/$tid.md"
}

task_list() {
  # API 模式：按状态分组
  if _need_api 2>/dev/null; then
    local resp=$(_api GET "/api/projects/$PROJECT_ID/tasks")
    T_JSON="$resp" python3 <<'PY'
import json, os
d = json.loads(os.environ["T_JSON"])
GREEN="\033[0;32m"; YELLOW="\033[1;33m"; CYAN="\033[0;36m"; DIM="\033[2m"; NC="\033[0m"
LABELS = {"todo":"📥 待接受","in_progress":"🔧 进行中","done":"✅ 完成","cancelled":"⛔ 已取消"}
buckets = d.get("buckets", {})
any_task = False
for st in ["todo","in_progress","done","cancelled"]:
    items = buckets.get(st, [])
    if not items: continue
    any_task = True
    print(f"\n{CYAN}━━ {LABELS.get(st, st)} ({len(items)}) ━━{NC}")
    for t in items:
        tid = t["id"]; title = t["title"]
        creator = t.get("creator",""); assignee = t.get("assignee","")
        updated = t.get("updated_at","")[:16]
        print(f"  {YELLOW}{tid}{NC}  @{creator} → @{assignee}  {title}")
        print(f"    {DIM}{updated}{NC}")
if not any_task:
    print(f"{GREEN}📭 本项目暂无任务{NC}")
PY
    return
  fi
  # 回退：文件模式（旧）
  echo -e "${CYAN}=== 进行中的任务（文件模式）===${NC}"
  for f in "$TASKS_DIR"/*.md; do
    [[ -f "$f" ]] || continue
    local tid=$(basename "$f" .md)
    local title=$(head -1 "$f" | sed 's/^# [^:]*: //')
    local owner=$(grep '当前负责' "$f" | head -1 | sed 's/.*当前负责.*: //')
    local status=$(grep '状态' "$f" | head -1 | sed 's/.*状态.*: //')
    printf "  ${YELLOW}%-15s${NC} [%-12s] %-8s %s\n" "$tid" "$status" "@$owner" "$title"
  done
}

task_show() {
  local tid="$1"
  if [[ -z "$tid" ]]; then echo "用法: task show <id>"; exit 1; fi
  # API 模式
  if _manager_alive; then
    local resp=$(_api GET "/api/tasks/$tid")
    local err=$(echo "$resp" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("error",""))' 2>/dev/null)
    if [[ -z "$err" ]]; then
      T_JSON="$resp" python3 <<'PY'
import json, os
t = json.loads(os.environ["T_JSON"])
GREEN="\033[0;32m"; YELLOW="\033[1;33m"; CYAN="\033[0;36m"; DIM="\033[2m"; BOLD="\033[1m"; NC="\033[0m"
print(f"{BOLD}{t['id']}: {t['title']}{NC}")
print(f"  状态:     {CYAN}{t.get('status','')}{NC}")
print(f"  创建者:   @{t.get('creator','')}")
print(f"  负责人:   @{t.get('assignee','')}")
print(f"  项目:     {t.get('project_id','')}")
print(f"  创建于:   {t.get('created_at','')}")
print(f"  更新于:   {t.get('updated_at','')}")
if t.get("description"):
    print(f"\n{BOLD}描述:{NC}")
    for line in t["description"].splitlines():
        print(f"  {line}")
print(f"\n{BOLD}时间线:{NC}")
for ev in t.get("timeline", []):
    at = ev.get("at","")[:16]
    who = ev.get("who","")
    typ = ev.get("type","")
    print(f"  {DIM}{at}{NC}  {YELLOW}[{who}]{NC} {typ}")
    if ev.get("text"):
        for line in str(ev["text"]).splitlines():
            print(f"      {line}")
PY
      return
    fi
  fi
  # 回退：文件模式
  local f="$TASKS_DIR/$tid.md"
  [[ -f "$f" ]] || f="$DONE_DIR/$tid.md"
  if [[ ! -f "$f" ]]; then echo "❌ 任务不存在: $tid"; exit 1; fi
  cat "$f"
}

# 接受任务
task_accept() {
  local me=$(require_whoami)
  local tid="$1"; shift || true
  local note="$*"
  if [[ -z "$tid" ]]; then echo "用法: task accept <id> [note]"; exit 1; fi
  _need_api || { echo "需要 Manager 才能实时推送"; exit 1; }
  local body=$(T_ACTOR="$me" T_TEXT="$note" python3 -c 'import json,os;print(json.dumps({"actor":os.environ["T_ACTOR"],"text":os.environ["T_TEXT"]}))')
  local resp=$(_api POST "/api/tasks/$tid/accept" "$body")
  local err=$(echo "$resp" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("error",""))' 2>/dev/null)
  if [[ -n "$err" ]]; then echo -e "${RED}❌ $err${NC}"; exit 1; fi
  echo -e "${GREEN}✅ 已接受 $tid${NC}"
  _print_push "$resp"
}

# 更新/汇报进度
task_update() {
  local me=$(require_whoami)
  local tid="$1"; shift || true
  local msg="$*"
  if [[ -z "$tid" || -z "$msg" ]]; then echo "用法: task update <id> <message>"; exit 1; fi
  _need_api || { echo "需要 Manager 才能实时推送"; exit 1; }
  local body=$(T_ACTOR="$me" T_TEXT="$msg" python3 -c 'import json,os;print(json.dumps({"actor":os.environ["T_ACTOR"],"text":os.environ["T_TEXT"]}))')
  local resp=$(_api POST "/api/tasks/$tid/update" "$body")
  local err=$(echo "$resp" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("error",""))' 2>/dev/null)
  if [[ -n "$err" ]]; then echo -e "${RED}❌ $err${NC}"; exit 1; fi
  echo -e "${GREEN}✅ 已汇报进度 $tid${NC}"
  _print_push "$resp"
}

# 完成任务（新版）
task_done_v2() {
  local me=$(require_whoami)
  local tid="$1"; shift || true
  local result="$*"
  if [[ -z "$tid" ]]; then echo "用法: task done <id> [result]"; exit 1; fi
  if _need_api 2>/dev/null; then
    local body=$(T_ACTOR="$me" T_TEXT="$result" python3 -c 'import json,os;print(json.dumps({"actor":os.environ["T_ACTOR"],"text":os.environ["T_TEXT"]}))')
    local resp=$(_api POST "/api/tasks/$tid/complete" "$body")
    local err=$(echo "$resp" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("error",""))' 2>/dev/null)
    if [[ -n "$err" ]]; then echo -e "${RED}❌ $err${NC}"; exit 1; fi
    echo -e "${GREEN}✅ 任务 $tid 已完成${NC}"
    _print_push "$resp"
    return
  fi
  # 回退到旧版文件模式
  task_done "$tid"
}

# 取消任务
task_cancel() {
  local me=$(require_whoami)
  local tid="$1"; shift || true
  local reason="$*"
  if [[ -z "$tid" ]]; then echo "用法: task cancel <id> [reason]"; exit 1; fi
  _need_api || { echo "需要 Manager"; exit 1; }
  local body=$(T_ACTOR="$me" T_TEXT="$reason" python3 -c 'import json,os;print(json.dumps({"actor":os.environ["T_ACTOR"],"text":os.environ["T_TEXT"]}))')
  local resp=$(_api POST "/api/tasks/$tid/cancel" "$body")
  local err=$(echo "$resp" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("error",""))' 2>/dev/null)
  if [[ -n "$err" ]]; then echo -e "${RED}❌ $err${NC}"; exit 1; fi
  echo -e "${YELLOW}⛔ 已取消 $tid${NC}"
  _print_push "$resp"
}

# 转派
task_reassign() {
  local me=$(require_whoami)
  local tid="$1"; local new_to="$2"; shift 2 || true
  local msg="$*"
  if [[ -z "$tid" || -z "$new_to" ]]; then echo "用法: task reassign <id> <new_assignee> [msg]"; exit 1; fi
  _need_api || { echo "需要 Manager"; exit 1; }
  local body=$(T_ACTOR="$me" T_ASSIGNEE="$new_to" T_TEXT="$msg" python3 -c 'import json,os;print(json.dumps({"actor":os.environ["T_ACTOR"],"assignee":os.environ["T_ASSIGNEE"],"text":os.environ["T_TEXT"]}))')
  local resp=$(_api POST "/api/tasks/$tid/reassign" "$body")
  local err=$(echo "$resp" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("error",""))' 2>/dev/null)
  if [[ -n "$err" ]]; then echo -e "${RED}❌ $err${NC}"; exit 1; fi
  echo -e "${GREEN}🔁 已转派 $tid → @$new_to${NC}"
  _print_push "$resp"
}

task_assign() {
  local me=$(require_whoami)
  local tid="$1"; local to="$2"; shift 2
  local msg="$*"
  local f="$TASKS_DIR/$tid.md"
  if [[ ! -f "$f" ]]; then echo "❌ 任务不存在: $tid"; exit 1; fi
  if [[ -z "$to" || -z "$msg" ]]; then echo "用法: task assign <id> <to> <message>"; exit 1; fi
  # 校验 to
  if ! python3 -c "import json,sys; m=json.load(open('$MEMBERS_FILE')); sys.exit(0 if any(x['id']=='$to' for x in m['members']) else 1)"; then
    echo "❌ 目标成员不存在: $to"; exit 1
  fi

  local now=$(date '+%Y-%m-%d %H:%M:%S')
  # 更新任务时间线
  cat >> "$f" <<EOF

### $now [$me → $to] 协作请求
$msg
EOF
  # 更新当前负责人 + 状态
  python3 <<PY
import re
content = open('$f').read()
content = re.sub(r'(- \*\*当前负责\*\*:) [^\n]+', r'\1 $to', content)
content = re.sub(r'(- \*\*状态\*\*:) [^\n]+', r'\1 in_progress', content)
content = re.sub(r'(- \*\*更新时间\*\*:) [^\n]+', r'\1 $now', content)
open('$f','w').write(content)
PY
  # 写入对方收件箱
  cat >> "$INBOX_DIR/$to.md" <<EOF

## $now | $tid | from $me
$msg

\`\`\`
team.sh task show $tid
\`\`\`
EOF
  # 触发桌面通知
  notify_member "$to" "$me" "$tid" "$msg"
  echo -e "${GREEN}✅ 已转派 $tid 给 $to${NC}"
}

task_message() {
  local me=$(require_whoami)
  local tid="$1"; shift
  local msg="$*"
  local f="$TASKS_DIR/$tid.md"
  if [[ ! -f "$f" ]]; then echo "❌ 任务不存在: $tid"; exit 1; fi

  local now=$(date '+%Y-%m-%d %H:%M:%S')
  cat >> "$f" <<EOF

### $now [$me] 更新
$msg
EOF
  python3 -c "
import re
c=open('$f').read()
c=re.sub(r'(- \*\*更新时间\*\*:) [^\n]+', r'\1 $now', c)
open('$f','w').write(c)
"
  # 通知任务的所有相关方（提取出现过的 [member] 标签去重）
  local creator=$(grep '创建者' "$f" | head -1 | sed 's/.*创建者.*: //')
  local owner=$(grep '当前负责' "$f" | head -1 | sed 's/.*当前负责.*: //')
  local participants=$(grep -oE '\[[a-z]+( → [a-z]+)?\]' "$f" | tr -d '[]' | tr ' →' '\n' | sort -u | grep -v "^$me$" | grep -v "^$")
  for p in $participants; do
    cat >> "$INBOX_DIR/$p.md" <<EOF

## $now | $tid | from $me (更新)
$msg
EOF
    notify_member "$p" "$me" "$tid" "更新: $msg"
  done
  echo -e "${GREEN}✅ 已添加消息到 $tid${NC}"
}

task_done() {
  local me=$(require_whoami)
  local tid="$1"
  local f="$TASKS_DIR/$tid.md"
  if [[ ! -f "$f" ]]; then echo "❌ 任务不存在或已完成: $tid"; exit 1; fi
  local now=$(date '+%Y-%m-%d %H:%M:%S')
  cat >> "$f" <<EOF

### $now [$me] ✅ 完成
EOF
  python3 -c "
import re
c=open('$f').read()
c=re.sub(r'(- \*\*状态\*\*:) [^\n]+', r'\1 done', c)
c=re.sub(r'(- \*\*更新时间\*\*:) [^\n]+', r'\1 $now', c)
open('$f','w').write(c)
"
  mv "$f" "$DONE_DIR/"
  echo -e "${GREEN}✅ 任务 $tid 已完成并归档${NC}"
}

cmd_inbox() {
  local me=$(require_whoami)
  local f="$INBOX_DIR/$me.md"
  if [[ ! -f "$f" || ! -s "$f" ]]; then
    echo -e "${GREEN}📭 收件箱为空${NC}"
    return
  fi
  echo -e "${CYAN}=== $me 的收件箱 ===${NC}"
  cat "$f"
}

cmd_inbox_clear() {
  local me=$(require_whoami)
  local f="$INBOX_DIR/$me.md"
  if [[ ! -f "$f" || ! -s "$f" ]]; then echo "📭 收件箱已空"; return; fi
  local stamp=$(date '+%Y-%m-%d_%H%M%S')
  local archive="$COLLAB_DIR/log/inbox_${me}_${stamp}.md"
  mv "$f" "$archive"
  touch "$f"
  echo -e "${GREEN}✅ 已清空收件箱（归档至 $archive）${NC}"
}

# 桌面通知（macOS）
notify_member() {
  local to="$1" from="$2" tid="$3" msg="$4"
  local short=$(echo "$msg" | head -c 80)
  osascript -e "display notification \"来自 ${from} | ${tid}: ${short}\" with title \"📨 ${to} 收到新协作消息\" sound name \"Glass\"" 2>/dev/null || true
}

# ========================================================================
# 👑 Leader 管理（配置团队分工和 system prompt）
# ========================================================================
cmd_leader() {
  local sub="$1"; shift
  case "$sub" in
    show)  leader_show ;;
    claim) leader_claim ;;
    set)   leader_set "$1" ;;
    *)     echo "用法: team.sh leader {show|claim|set <new_leader_id>}"; exit 1 ;;
  esac
}

leader_show() {
  _need_api || exit 1
  local resp=$(_api GET "/api/data")
  DATA="$resp" PID="$PROJECT_ID" python3 <<'PY'
import json, os
d = json.loads(os.environ["DATA"])
pid = os.environ["PID"]
p = next((x for x in d.get("projects", []) if x["id"] == pid), None)
if not p:
    print(f"❌ 项目 {pid} 不存在"); exit(1)
lid = (p.get("leader_id") or "").strip()
members = {m["id"]: m for m in d.get("members", [])}
if lid:
    lm = members.get(lid, {})
    print(f"👑 项目 {p['name']} (id={pid}) 的 Leader:")
    print(f"   @{lid} — {lm.get('name','')} ({lm.get('role','')})")
else:
    print(f"⚠️  项目 {p['name']} (id={pid}) 尚未指定 Leader")
    print(f"   任何成员可运行 `team.sh leader claim` 自认为 Leader")
PY
}

leader_claim() {
  local me=$(require_whoami)
  _need_api || exit 1
  local body=$(T_ACTOR="$me" python3 -c 'import json,os;print(json.dumps({"actor":os.environ["T_ACTOR"],"leader_id":os.environ["T_ACTOR"]}))')
  local resp=$(_api PATCH "/api/projects/$PROJECT_ID" "$body")
  local err=$(echo "$resp" | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d.get("error",""))' 2>/dev/null)
  if [[ -n "$err" ]]; then echo -e "${RED}❌ $err${NC}"; exit 1; fi
  echo -e "${GREEN}👑 @$me 已成为项目 Leader${NC}"
}

leader_set() {
  local me=$(require_whoami)
  local new_id="$1"
  if [[ -z "$new_id" ]]; then echo "用法: team.sh leader set <new_leader_id>"; exit 1; fi
  _need_api || exit 1
  local body=$(T_ACTOR="$me" T_NEW="$new_id" python3 -c 'import json,os;print(json.dumps({"actor":os.environ["T_ACTOR"],"leader_id":os.environ["T_NEW"]}))')
  local resp=$(_api PATCH "/api/projects/$PROJECT_ID" "$body")
  local err=$(echo "$resp" | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d.get("error",""))' 2>/dev/null)
  if [[ -n "$err" ]]; then echo -e "${RED}❌ $err${NC}"; exit 1; fi
  echo -e "${GREEN}🔁 Leader 已转让: @$me → @$new_id${NC}"
  # 通知新 Leader
  curl -sS -X POST "${MANAGER_URL}/api/projects/${PROJECT_ID}/broadcast" -H "Content-Type: application/json" \
    -d "$(T_MSG="👑 [Leader 变更] @$me 已把本项目 Leader 转让给 @$new_id" python3 -c 'import json,os;print(json.dumps({"text":os.environ["T_MSG"]}))')" >/dev/null 2>&1
}

# ========================================================================
# 📋 role 管理
# ========================================================================
cmd_role() {
  local sub="$1"; shift
  case "$sub" in
    show) role_show "$1" ;;
    set)  role_set  "$1" "${@:2}" ;;
    *)    echo "用法: team.sh role {show|set} <member_id> [new_role]"; exit 1 ;;
  esac
}

role_show() {
  local mid="$1"
  if [[ -z "$mid" ]]; then echo "用法: team.sh role show <member_id>"; exit 1; fi
  _need_api || exit 1
  local resp=$(_api GET "/api/data")
  DATA="$resp" MID="$mid" python3 <<'PY'
import json, os
d = json.loads(os.environ["DATA"])
mid = os.environ["MID"]
m = next((x for x in d.get("members", []) if x["id"] == mid), None)
if not m: print(f"❌ 成员 {mid} 不存在"); exit(1)
print(f"@{mid} ({m.get('name','')})")
print(f"  角色: {m.get('role','') or '(未设置)'}")
PY
}

role_set() {
  local me=$(require_whoami)
  local mid="$1"; shift || true
  local new_role="$*"
  if [[ -z "$mid" || -z "$new_role" ]]; then echo "用法: team.sh role set <member_id> <new_role>"; exit 1; fi
  _need_api || exit 1
  local body=$(T_ACTOR="$me" T_PID="$PROJECT_ID" T_ROLE="$new_role" python3 -c '
import json,os
print(json.dumps({"actor":os.environ["T_ACTOR"],"project_id":os.environ["T_PID"],"role":os.environ["T_ROLE"]}))')
  local resp=$(_api PATCH "/api/members/$mid" "$body")
  local err=$(echo "$resp" | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d.get("error",""))' 2>/dev/null)
  if [[ -n "$err" ]]; then echo -e "${RED}❌ $err${NC}"; exit 1; fi
  echo -e "${GREEN}✅ @$mid 的角色已更新为: $new_role${NC}"
}

# ========================================================================
# 📝 prompt 管理（项目级 / 成员级 system_prompt）
# ========================================================================
cmd_prompt() {
  local sub="$1"; shift
  case "$sub" in
    show-project) prompt_show_project ;;
    set-project)  prompt_set_project ;;
    show-member)  prompt_show_member "$1" ;;
    set-member)   prompt_set_member  "$1" ;;
    *) echo "用法: team.sh prompt {show-project|set-project|show-member <mid>|set-member <mid>}"; exit 1 ;;
  esac
}

prompt_show_project() {
  _need_api || exit 1
  local resp=$(_api GET "/api/data")
  DATA="$resp" PID="$PROJECT_ID" python3 <<'PY'
import json, os
d = json.loads(os.environ["DATA"])
pid = os.environ["PID"]
p = next((x for x in d.get("projects", []) if x["id"] == pid), None)
if not p: print(f"❌ 项目 {pid} 不存在"); exit(1)
sp = (p.get("system_prompt") or "").strip()
print(f"📌 {p['name']} (id={pid}) 项目级 system_prompt:")
print("─" * 60)
print(sp or "(未设置)")
print("─" * 60)
print(f"字符数: {len(sp)}")
PY
}

prompt_set_project() {
  local me=$(require_whoami)
  _need_api || exit 1
  if [[ -t 0 ]]; then
    echo -e "${YELLOW}请通过 stdin 输入 system_prompt 内容（Ctrl+D 结束）：${NC}" >&2
  fi
  local content=$(cat)
  if [[ -z "$content" ]]; then echo "❌ 空内容，已取消"; exit 1; fi
  local body=$(T_ACTOR="$me" T_SP="$content" python3 -c '
import json,os
print(json.dumps({"actor":os.environ["T_ACTOR"],"system_prompt":os.environ["T_SP"]}))')
  local resp=$(_api PATCH "/api/projects/$PROJECT_ID" "$body")
  local err=$(echo "$resp" | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d.get("error",""))' 2>/dev/null)
  if [[ -n "$err" ]]; then echo -e "${RED}❌ $err${NC}"; exit 1; fi
  echo -e "${GREEN}✅ 项目级 system_prompt 已更新（${#content} 字符）${NC}"
  echo -e "${CYAN}提示: 所有成员会话需要重启才能看到新指令（Manager UI 里点重启）${NC}"
}

prompt_show_member() {
  local mid="$1"
  if [[ -z "$mid" ]]; then echo "用法: team.sh prompt show-member <mid>"; exit 1; fi
  _need_api || exit 1
  local resp=$(_api GET "/api/data")
  DATA="$resp" MID="$mid" python3 <<'PY'
import json, os
d = json.loads(os.environ["DATA"])
mid = os.environ["MID"]
m = next((x for x in d.get("members", []) if x["id"] == mid), None)
if not m: print(f"❌ 成员 {mid} 不存在"); exit(1)
sp = (m.get("system_prompt") or "").strip()
print(f"🎯 @{mid} ({m.get('name','')}) 个人 system_prompt:")
print("─" * 60)
print(sp or "(未设置)")
print("─" * 60)
print(f"字符数: {len(sp)}")
PY
}

prompt_set_member() {
  local me=$(require_whoami)
  local mid="$1"
  if [[ -z "$mid" ]]; then echo "用法: team.sh prompt set-member <mid> (内容从 stdin 读)"; exit 1; fi
  _need_api || exit 1
  if [[ -t 0 ]]; then
    echo -e "${YELLOW}请通过 stdin 输入 @$mid 的 system_prompt 内容（Ctrl+D 结束）：${NC}" >&2
  fi
  local content=$(cat)
  if [[ -z "$content" ]]; then echo "❌ 空内容，已取消"; exit 1; fi
  local body=$(T_ACTOR="$me" T_PID="$PROJECT_ID" T_SP="$content" python3 -c '
import json,os
print(json.dumps({"actor":os.environ["T_ACTOR"],"project_id":os.environ["T_PID"],"system_prompt":os.environ["T_SP"]}))')
  local resp=$(_api PATCH "/api/members/$mid" "$body")
  local err=$(echo "$resp" | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d.get("error",""))' 2>/dev/null)
  if [[ -n "$err" ]]; then echo -e "${RED}❌ $err${NC}"; exit 1; fi
  echo -e "${GREEN}✅ @$mid 的 system_prompt 已更新（${#content} 字符）${NC}"
  echo -e "${CYAN}提示: @$mid 需要重启会话才能看到新指令${NC}"
}

# Main dispatcher
case "$1" in
  whoami)        shift; cmd_whoami "$@" ;;
  members)       cmd_members ;;
  add-member)    shift; cmd_add_member "$@" ;;
  remove-member) shift; cmd_remove_member "$@" ;;
  task)          shift; cmd_task "$@" ;;
  leader)        shift; cmd_leader "$@" ;;
  role)          shift; cmd_role "$@" ;;
  prompt)        shift; cmd_prompt "$@" ;;
  inbox)         cmd_inbox ;;
  inbox-clear)   cmd_inbox_clear ;;
  ""|-h|--help)  usage ;;
  *)             echo "未知命令: $1"; usage; exit 1 ;;
esac
