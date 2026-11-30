#!/bin/bash

# 猫检测系统安装脚本（树莓派）

set -e

INSTALL_DIR="${INSTALL_DIR:-$HOME/rpi-yard-monitor}"

echo "=== 猫检测系统安装脚本 ==="

# 检查是否为树莓派
if ! command -v vcgencmd &> /dev/null; then
    echo "警告: 未检测到树莓派环境，继续安装..."
fi

# 创建安装目录
echo "创建安装目录: $INSTALL_DIR"
sudo mkdir -p "$INSTALL_DIR"
sudo chown "$USER:$USER" "$INSTALL_DIR"

# 克隆代码（如果从 Git 安装）
# git clone https://github.com/<your-username>/rpi-yard-monitor.git "$INSTALL_DIR"

# 或者从当前目录复制
if [ -d "./src" ]; then
    echo "复制项目文件..."
    cp -r ./src "$INSTALL_DIR/"
    cp -r ./config "$INSTALL_DIR/"
    cp -r ./models "$INSTALL_DIR/"
    cp -r ./scripts "$INSTALL_DIR/"
    cp pyproject.toml "$INSTALL_DIR/"
    cp README.md "$INSTALL_DIR/"
fi

# 安装 uv
echo "安装 uv..."
if ! command -v uv &> /dev/null; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
fi

# 安装 Python 依赖
echo "安装 Python 依赖..."
cd "$INSTALL_DIR"
uv sync

# 创建数据目录
echo "创建数据目录..."
mkdir -p "$INSTALL_DIR/data/frames"
mkdir -p "$INSTALL_DIR/data/detections"
mkdir -p "$INSTALL_DIR/data/logs"

# 创建配置文件
if [ ! -f "$INSTALL_DIR/config/config.yaml" ]; then
    echo "创建配置文件..."
    cp "$INSTALL_DIR/config/config.example.yaml" "$INSTALL_DIR/config/config.yaml"
    echo "请编辑 $INSTALL_DIR/config/config.yaml 配置摄像头和检测参数"
fi

# 创建环境变量文件
if [ ! -f "$INSTALL_DIR/.env" ]; then
    echo "创建环境变量模板..."
    cat > "$INSTALL_DIR/.env" << 'EOF'
R2_ACCESS_KEY=your_r2_access_key
R2_SECRET_KEY=your_r2_secret_key
PUSH_API_KEY=your_push_api_key
EOF
    echo "请编辑 $INSTALL_DIR/.env 设置敏感信息"
fi

# 安装 systemd 服务（可选）
read -p "是否安装为 systemd 服务？[y/N] " install_service
if [[ "$install_service" =~ ^[Yy]$ ]]; then
    echo "安装 systemd 服务..."
    sudo cp "$INSTALL_DIR/systemd/cat-detector.service" /etc/systemd/system/
    sudo cp "$INSTALL_DIR/systemd/cat-detector-control.service" /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable cat-detector
    echo "服务已启用，使用以下命令管理："
    echo "  启动: sudo systemctl start cat-detector"
    echo "  停止: sudo systemctl stop cat-detector"
    echo "  状态: sudo systemctl status cat-detector"
    echo "注意: systemd 单元中的用户与路径默认为 pi / /home/pi/rpi-yard-monitor，如环境不同请先修改"
fi

echo ""
echo "=== 安装完成 ==="
echo "后续步骤："
echo "1. 编辑 $INSTALL_DIR/config/config.yaml"
echo "2. 编辑 $INSTALL_DIR/.env 设置环境变量"
echo "3. 运行: cd $INSTALL_DIR && uv run python -m src.main"
echo "或使用 systemd 服务: sudo systemctl start cat-detector"