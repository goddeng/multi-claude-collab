#!/bin/bash
# Collab Manager - 团队协作控制面板
# 独立运行，不依赖 iTerm 窗口

COLLAB_DIR="$HOME/Object/collab"
SCRIPTS_DIR="$COLLAB_DIR/scripts"

show_menu() {
  clear
  echo "╔══════════════════════════════════════╗"
  echo "║      🎯 团队协作控制面板              ║"
  echo "╠══════════════════════════════════════╣"
  echo "║                                      ║"
  echo "║  1. 打开团队窗口                     ║"
  echo "║  2. 查看团队成员                     ║"
  echo "║  3. 查看活跃任务                     ║"
  echo "║  4. 查看收件箱                       ║"
  echo "║  5. 新建任务                         ║"
  echo "║  6. 管理成员                         ║"
  echo "║  7. 管理团队                         ║"
  echo "║                                      ║"
  echo "║  q. 退出                             ║"
  echo "║                                      ║"
  echo "╚══════════════════════════════════════╝"
  echo ""
  printf "选择操作: "
}

menu_open_team() {
  echo ""
  echo "=== 团队列表 ==="
  "$SCRIPTS_DIR/open-team.sh" list
  echo ""
  echo "输入团队ID打开，或输入成员ID打开单个，或 all 全部打开"
  printf "> "
  read -r choice
  if [[ -n "$choice" ]]; then
    "$SCRIPTS_DIR/open-team.sh" "$choice"
  fi
}

menu_members() {
  echo ""
  "$SCRIPTS_DIR/team.sh" members
}

menu_tasks() {
  echo ""
  "$SCRIPTS_DIR/team.sh" task list
  echo ""
  printf "输入任务ID查看详情(回车跳过): "
  read -r tid
  if [[ -n "$tid" ]]; then
    "$SCRIPTS_DIR/team.sh" task show "$tid"
  fi
}

menu_inbox() {
  echo ""
  printf "查看谁的收件箱(成员 ID): "
  read -r mid
  if [[ -n "$mid" ]]; then
    COLLAB_MEMBER_ID="$mid" "$SCRIPTS_DIR/team.sh" inbox
  fi
}

menu_new_task() {
  echo ""
  printf "任务标题: "
  read -r title
  if [[ -z "$title" ]]; then return; fi
  printf "创建者身份(成员 ID): "
  read -r creator
  if [[ -z "$creator" ]]; then return; fi
  COLLAB_MEMBER_ID="$creator" "$SCRIPTS_DIR/team.sh" task new "$title"
  echo ""
  printf "是否转派？(输入目标成员ID，回车跳过): "
  read -r assignee
  if [[ -n "$assignee" ]]; then
    # 获取刚创建的任务ID（最新的文件）
    tid=$(ls -t "$COLLAB_DIR/tasks/active/" 2>/dev/null | head -1 | sed 's/\.md$//')
    if [[ -n "$tid" ]]; then
      printf "转派消息: "
      read -r msg
      COLLAB_MEMBER_ID="$creator" "$SCRIPTS_DIR/team.sh" task assign "$tid" "$assignee" "$msg"
    fi
  fi
}

menu_manage_members() {
  echo ""
  echo "1. 添加成员"
  echo "2. 移除成员"
  printf "> "
  read -r choice
  case "$choice" in
    1)
      printf "成员ID: "; read -r id
      printf "名称: "; read -r name
      printf "项目路径: "; read -r path
      printf "角色: "; read -r role
      "$SCRIPTS_DIR/team.sh" add-member "$id" "$name" "$path" "$role"
      ;;
    2)
      printf "要移除的成员ID: "; read -r id
      "$SCRIPTS_DIR/team.sh" remove-member "$id"
      ;;
  esac
}

menu_manage_teams() {
  echo ""
  "$SCRIPTS_DIR/open-team.sh" list
  echo ""
  echo "编辑团队请修改: $COLLAB_DIR/members.json"
  echo "修改 teams 数组里的 members 列表即可"
  echo ""
  printf "按回车返回..."
  read -r
}

# Main loop
while true; do
  show_menu
  read -r opt
  case "$opt" in
    1) menu_open_team ;;
    2) menu_members ;;
    3) menu_tasks ;;
    4) menu_inbox ;;
    5) menu_new_task ;;
    6) menu_manage_members ;;
    7) menu_manage_teams ;;
    q|Q) echo "再见！"; exit 0 ;;
    *) echo "无效选项" ;;
  esac
  echo ""
  printf "按回车继续..."
  read -r
done
