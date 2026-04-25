#!/bin/bash
# 启动 Collab 团队管理 Web UI
# 用法: ./start.sh [port]

HERE="$(cd "$(dirname "$0")" && pwd)"
PORT="${1:-7777}"
PID_FILE="$HERE/.server.pid"
LOG_FILE="$HERE/.server.log"

# 如果已有进程在跑同一端口，先提示
if lsof -i ":$PORT" -sTCP:LISTEN -t >/dev/null 2>&1; then
  EXISTING=$(lsof -i ":$PORT" -sTCP:LISTEN -t | head -1)
  echo "⚠️  端口 $PORT 已被占用 (PID=$EXISTING)"
  read -p "是否 [k]ill 旧进程重启 / [o]pen 浏览器 / [c]ancel ? [k/O/c] " yn
  case "$yn" in
    k|K)
      echo "🔪 kill $EXISTING"
      kill -9 $EXISTING
      sleep 0.8
      ;;
    c|C)
      exit 0
      ;;
    *)
      open "http://127.0.0.1:$PORT/"
      exit 0
      ;;
  esac
fi

echo "🚀 启动 Collab Manager (port $PORT)..."
cd "$HERE"
COLLAB_MANAGER_PORT="$PORT" nohup python3 server.py > "$LOG_FILE" 2>&1 &
echo $! > "$PID_FILE"

# 等服务起来
for i in 1 2 3 4 5 6 7 8; do
  sleep 0.3
  if curl -s "http://127.0.0.1:$PORT/api/status" > /dev/null 2>&1; then
    echo "✅ 已启动 (PID=$(cat "$PID_FILE"))"
    echo "   日志: $LOG_FILE"
    open "http://127.0.0.1:$PORT/"
    exit 0
  fi
done

echo "❌ 启动超时，看日志:"
tail -20 "$LOG_FILE"
exit 1
