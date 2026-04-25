#!/bin/bash
# 团队窗口管理器
# 一个团队 = 一个 iTerm2 窗口，成员 = Tab
#
# 用法:
#   open-team.sh                    # 打开所有团队
#   open-team.sh <team_id>          # 只打开某个团队
#   open-team.sh <member_id>        # 只打开某个成员
#   open-team.sh list               # 列出所有团队和成员

COLLAB_DIR="$HOME/Object/collab"
MEMBERS_FILE="$COLLAB_DIR/members.json"
# iTerm2 Profile 映射文件（每行 "<member_id>=<iterm2 profile name>"）
PROFILES_FILE="${COLLAB_PROFILES_FILE:-$COLLAB_DIR/scripts/iterm-profiles.conf}"

# 列出团队和成员
cmd_list() {
  python3 - "$MEMBERS_FILE" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
teams = data.get("teams", [])
members = {m["id"]: m for m in data.get("members", [])}

for team in teams:
    print(f"\n  📁 {team['name']} ({team['id']})")
    for mid in team.get("members", []):
        m = members.get(mid, {})
        if m:
            print(f"     └─ {m['id']:<10} {m.get('name',''):<12} {m.get('project_path','')}")

grouped = set()
for t in teams:
    grouped.update(t.get("members", []))
ungrouped = [m for m in data.get("members", []) if m["id"] not in grouped]
if ungrouped:
    print(f"\n  📁 未分组")
    for m in ungrouped:
        print(f"     └─ {m['id']:<10} {m.get('name',''):<12} {m.get('project_path','')}")
PY
}

# 根据 member_id 获取 iTerm2 Profile Name
# 优先级:
#   1. $PROFILES_FILE 里的 "<mid>=<profile>" 行（用户自定义，gitignored）
#   2. members.json / projects.json 里成员的 iterm_profile 字段（如有）
#   3. 空 — Manager 启动时会用 Default profile
get_profile_name() {
  local mid="$1"
  # 1. 自定义映射文件
  if [[ -f "$PROFILES_FILE" ]]; then
    local p
    p=$(grep -E "^${mid}=" "$PROFILES_FILE" 2>/dev/null | head -1 | cut -d'=' -f2-)
    if [[ -n "$p" ]]; then echo "$p"; return; fi
  fi
  # 2. members.json 的 iterm_profile 字段
  if [[ -f "$MEMBERS_FILE" ]]; then
    local p
    p=$(MID="$mid" MFILE="$MEMBERS_FILE" python3 -c '
import json, os
mid = os.environ["MID"]
try:
    d = json.load(open(os.environ["MFILE"]))
    for m in d.get("members", []):
        if m.get("id") == mid:
            print((m.get("iterm_profile") or "").strip())
            break
except Exception:
    pass
' 2>/dev/null)
    if [[ -n "$p" ]]; then echo "$p"; return; fi
  fi
  # 3. 兜底 — 空字符串（让 iTerm2 用默认 profile）
  echo ""
}

# 打开一个团队：一个窗口 + 多个 Tab
# 关键：用单次 AppleScript 调用完成一个窗口的所有 Tab
open_team_window() {
  local team_id="$1"
  local team_name="$2"
  shift 2
  local member_ids=("$@")

  if [[ ${#member_ids[@]} -eq 0 ]]; then return; fi

  # 收集有效的 Profile 名
  local profiles=()
  for mid in "${member_ids[@]}"; do
    local pname
    pname=$(get_profile_name "$mid")
    [[ -n "$pname" ]] && profiles+=("$pname")
  done
  [[ ${#profiles[@]} -eq 0 ]] && return

  local first="${profiles[0]}"

  # 构建 AppleScript：第一个 create window，其余 create tab
  local script="
tell application \"iTerm\"
  activate
  set newWindow to (create window with profile \"$first\")
  tell newWindow"

  for p in "${profiles[@]:1}"; do
    script+="
    create tab with profile \"$p\""
  done

  script+="
    select first tab
  end tell
end tell"

  # 用独立子进程执行，避免多团队被 iTerm 合并到同一窗口
  osascript -e "$script" &
  wait $!
  echo "✅ 已打开 [$team_name] (${#profiles[@]} 个 Tab)"
}

# 打开单个成员
open_single_member() {
  local mid="$1"
  local pname
  pname=$(get_profile_name "$mid")
  if [[ -z "$pname" ]]; then
    echo "❌ 找不到成员 $mid 的 Profile"
    return 1
  fi
  osascript -e "
tell application \"iTerm\"
  activate
  create window with profile \"$pname\"
end tell"
  echo "✅ 已打开 [$mid]"
}

# 从 members.json 读取一个团队的成员列表
get_team_members() {
  python3 - "$MEMBERS_FILE" "$1" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
target = sys.argv[2]
for team in data.get("teams", []):
    if team["id"] == target:
        print(f"{team['name']}")
        print(",".join(team.get("members", [])))
        break
PY
}

# 打开指定团队
open_team_by_id() {
  local tid="$1"
  local info
  info=$(get_team_members "$tid")
  if [[ -z "$info" ]]; then
    echo "❌ 团队不存在: $tid"
    return 1
  fi
  local tname
  tname=$(echo "$info" | head -1)
  local mids_str
  mids_str=$(echo "$info" | tail -1)
  IFS=',' read -ra marr <<< "$mids_str"
  open_team_window "$tid" "$tname" "${marr[@]}"
}

# Main
case "$1" in
  list|-l)
    cmd_list
    ;;
  ""|all)
    # 打开所有团队，每个团队之间等 2 秒确保独立窗口
    local_teams=$(python3 - "$MEMBERS_FILE" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
for team in data.get("teams", []):
    print(team["id"])
PY
)
    first_team=true
    while IFS= read -r tid; do
      if $first_team; then
        first_team=false
      else
        sleep 3
      fi
      open_team_by_id "$tid"
    done <<< "$local_teams"
    ;;
  *)
    # 判断是团队 ID 还是成员 ID
    is_what=$(python3 -c "
import json
d=json.load(open('$MEMBERS_FILE'))
if any(t['id']=='$1' for t in d.get('teams',[])):
    print('team')
elif any(m['id']=='$1' for m in d.get('members',[])):
    print('member')
else:
    print('none')
")
    case "$is_what" in
      team)   open_team_by_id "$1" ;;
      member) open_single_member "$1" ;;
      *)
        echo "❌ 未知的团队或成员: $1"
        cmd_list
        exit 1
        ;;
    esac
    ;;
esac
