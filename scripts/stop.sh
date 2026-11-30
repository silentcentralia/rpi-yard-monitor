#!/bin/bash

# 停止猫检测系统

echo "停止猫检测系统..."

# 如果使用 systemd
if systemctl is-active --quiet cat-detector; then
    sudo systemctl stop cat-detector
    echo "systemd 服务已停止"
    exit 0
fi

# 如果是手动运行的进程（python -m src.main）
PID=$(pgrep -f "src.main")
if [ -n "$PID" ]; then
    kill $PID
    echo "进程已停止 (PID: $PID)"
else
    echo "未找到运行中的进程"
fi