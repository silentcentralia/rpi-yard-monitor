#!/usr/bin/env python3
"""控制服务启动脚本

独立运行，供 systemd 管理。
"""

import os
import sys
from pathlib import Path

# 基于脚本位置动态定位项目根目录
PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from src.control import run_control_server

# 从环境变量读取配置
port = int(os.environ.get("CONTROL_PORT", "8080"))
api_key = os.environ.get("CONTROL_API_KEY")
config_path = os.environ.get("CONFIG_PATH", str(PROJECT_DIR / "config" / "config.yaml"))

if not api_key:
    print("Error: CONTROL_API_KEY environment variable required")
    sys.exit(1)

run_control_server(port=port, api_key=api_key, config_path=config_path)