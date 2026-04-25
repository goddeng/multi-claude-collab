#!/bin/bash
# 停止 Collab 团队管理 Web UI
HERE="$(cd "$(dirname "$0")" && pwd)"
PID_FILE="$HERE/.server.pid"
PORT="${COLLAB_MANAGER_PORT:-7777}"

kill_by_port() {
  local port="$1"
  local pids=$(lsof -iTCP:$port -sTCP:LISTEN -t 2>/dev/null)
  if [[ -n "$pids" ]]; then
    echo "🔪 按端口 $port 找到进程: $pids"
    for p in $pids; do kill -9 $p 2>/dev/null; done
    return 0
  fi
  return 1
}

# 1. PID 文件
if [[ -f "$PID_FILE" ]]; then
  PID=$(cat "$PID_FILE")
  if kill -0 "$PID" 2>/dev/null; then
    kill -9 "$PID" && echo "✅ 已停止 (PID=$PID)"
  fi
  rm -f "$PID_FILE"
fi

# 2. 端口兜底（更可靠）
if kill_by_port "$PORT"; then
  echo "✅ 已按端口关闭"
fi

# 3. 进程名兜底
pkill -9 -f "server.py" 2>/dev/null && echo "✅ 进程名兜底清理"

sleep 0.5
if lsof -iTCP:$PORT -sTCP:LISTEN -t >/dev/null 2>&1; then
  echo "⚠️  端口 $PORT 仍被占用"
  lsof -iTCP:$PORT -sTCP:LISTEN
else
  echo "✅ 端口 $PORT 已释放"
fi
