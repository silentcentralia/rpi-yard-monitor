#!/bin/bash

# 部署脚本（在树莓派上执行）：拉取代码、按需同步依赖、重启服务并自检
#
# 用法：
#   ./scripts/deploy.sh
#
# 也可以从开发机远程执行：
#   ssh <user>@<pi-host> 'cd ~/rpi-yard-monitor && ./scripts/deploy.sh'
#
# 可用环境变量覆盖：BRANCH（默认 main）、SERVICE（默认 cat-detector）、
# CONTROL_SERVICE（默认 cat-detector-control）

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"

BRANCH="${BRANCH:-main}"
SERVICE="${SERVICE:-cat-detector}"
CONTROL_SERVICE="${CONTROL_SERVICE:-cat-detector-control}"

cd "$PROJECT_DIR"

# 变量一律用 ${} 界定：紧跟其后的全角字符会被 bash 当成变量名的一部分
echo "=== 部署开始：${PROJECT_DIR}（分支 ${BRANCH}）==="

# 未提交的改动会让 git merge 中途失败并留下烂摊子，先拦下来。
# 未跟踪文件（如本地备份）不参与合并，不算数。
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "错误: 工作区有未提交的改动，请先处理后再部署：" >&2
    git status --short >&2
    exit 1
fi

BEFORE="$(git rev-parse HEAD)"

echo "拉取代码..."
git fetch origin "$BRANCH"
# --ff-only：远端历史若与本地分叉，宁可报错也不要悄悄产生合并提交
git merge --ff-only "origin/$BRANCH"

AFTER="$(git rev-parse HEAD)"

if [ "$BEFORE" = "$AFTER" ]; then
    echo "代码已是最新（${AFTER:0:7}），无需重启"
    exit 0
fi

echo "更新: ${BEFORE:0:7} -> ${AFTER:0:7}"
git log --oneline "$BEFORE..$AFTER" | sed 's/^/  /'

CHANGED="$(git diff --name-only "$BEFORE" "$AFTER")"

# 只有依赖声明变了才需要重装，否则每次部署都白跑一遍解析
if grep -qx "pyproject.toml" <<< "$CHANGED"; then
    UV_BIN="$(command -v uv || true)"
    if [ -z "$UV_BIN" ] && [ -x "$HOME/.local/bin/uv" ]; then
        UV_BIN="$HOME/.local/bin/uv"
    fi
    if [ -z "$UV_BIN" ]; then
        echo "错误: 依赖有变化但找不到 uv，请手动执行 uv sync" >&2
        exit 1
    fi
    echo "依赖声明有变化，执行 uv sync..."
    "$UV_BIN" sync
fi

echo "重启服务 ${SERVICE} 与 ${CONTROL_SERVICE}..."
# journalctl 的 --since 用 epoch，记下重启时刻，只关心这之后的日志
RESTART_TS="$(date +%s)"
sudo -n systemctl restart "$SERVICE"

# 控制服务跑的是同一份代码（面板读写的单位换算、参数校验都在里面）。不重启
# 它的话，改动后的检测进程配着一个按旧口径读写配置的控制服务：面板上看到的
# 数值会静默跑偏，保存一次就把配置写坏
sudo -n systemctl restart "$CONTROL_SERVICE"

echo "等待服务就绪..."
ready=0
for _ in $(seq 1 30); do
    if ! systemctl is-active --quiet "$SERVICE"; then
        echo "错误: ${SERVICE} 启动后退出，最近日志：" >&2
        journalctl -u "$SERVICE" -n 30 --no-pager >&2
        exit 1
    fi

    RECENT_LOG="$(journalctl -u "$SERVICE" --since "@$RESTART_TS" --no-pager 2>/dev/null || true)"
    if [[ "$RECENT_LOG" == *"Camera started"* ]]; then
        ready=1
        break
    fi
    sleep 1
done

if [ "$ready" -ne 1 ]; then
    echo "警告: 30 秒内未看到摄像头就绪日志，服务仍在运行，最近日志：" >&2
    journalctl -u "$SERVICE" -n 20 --no-pager >&2
    exit 1
fi

if ! systemctl is-active --quiet "$CONTROL_SERVICE"; then
    echo "错误: ${CONTROL_SERVICE} 启动后退出，最近日志：" >&2
    journalctl -u "$CONTROL_SERVICE" -n 30 --no-pager >&2
    exit 1
fi

echo "=== 部署完成：${SERVICE} 与 ${CONTROL_SERVICE} 运行中（${AFTER:0:7}）==="
