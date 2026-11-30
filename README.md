# rpi-yard-monitor

一个自用的树莓派院子检测小工具，最初是为了看看院子里有没有猫（或人）经过而慢慢攒起来的。整体基于树莓派 5 + Cloudflare 免费额度搭建，包含本地视觉检测、私有云端存图以及一个简易的 Web 监看与控制面板。

代码主要围绕个人硬件环境（树莓派 5 + IMX219 摄像头）不断修修补补而成，难免有粗糙或不够通用的地方，放在这里供有类似想法的朋友参考。

## 主要功能

- **两级目标检测**：先用 OpenCV 做运动检测（按最大连通域面积占比过滤风吹草动），触发后再调用 YOLOv8n 识别猫（`cat`）和人（`person`），支持推理间隔、单目标冷却时间与各类独立置信度阈值。
- **暗光与画质适配**：使用 Picamera2 以 1640×1232（全传感器 2×2 合并）采集，附带一份基于 libcamera 默认配置微调的 IMX219 调参文件（`config/imx219-tuning.json`），用于放宽暗光曝光上限。
- **私有存储与断网重试**：检测结果上传至私有 Cloudflare R2，同时本地短期留存并定时清理；网络中断时任务写入本地待传队列，恢复后自动补传。
- **Web 监看与远程控制（Cloudflare Workers）**：
  - 密码登录 + JWT 认证 + KV 防暴力破解锁定。
  - **按需实时画面**：仅在打开网页时经 Cloudflare Tunnel 从树莓派现拉最新帧及拍摄参数（快门、增益、色温），同时缓存一份到 R2 供断连兜底；无人访问时不产生实时图流量，页面闲置 5 分钟自动暂停轮询。
  - **历史记录与手动抓拍**：支持按快捷日期或月历查看历史检测图，并可一键手动保存当前画面。
  - **系统监控与在线调参**：查看树莓派 CPU、内存、磁盘、温度与负载；远程启停/重启服务，在线调整检测参数并通过 `SIGHUP` 热重载，无需重启进程。
  - **后备控制通道（可选）**：当 Tunnel 断开时，树莓派控制服务可按设定周期主动轮询 Worker 获取待执行指令并上报心跳。

## 系统架构

```text
树莓派 5 (Picamera2 + OpenCV + YOLOv8n)
  ├── 检测进程 (src.main) ──▶ 上传检测图 ──▶ Cloudflare R2 (私有存储)
  └── 控制服务 (HTTP API / 后备轮询) ◀──▶ Cloudflare Tunnel ◀──▶ Web Worker (监控面板 + R2 代理)
```

## 目录结构

```text
├── src/
│   ├── main.py           # 检测主程序入口
│   ├── detector/         # 运动检测与 YOLO 推理
│   ├── uploader/         # Cloudflare R2 上传客户端
│   ├── storage/          # 本地存储、定时清理与断网重试队列
│   ├── control/          # 树莓派本地控制服务与后备轮询线程
│   └── utils/            # 配置校验、日志、网络探测、系统监控与拍摄参数提取
├── workers/
│   ├── web/              # Web 面板、认证、R2/Tunnel 代理与后备指令槽
│   └── shared/           # 共享校验与常量时间比较工具
├── config/
│   ├── config.example.yaml   # 完整配置模板（所有必填项均需显式填写）
│   └── imx219-tuning.json    # IMX219 暗光调参文件（基于 libcamera 默认配置修改）
├── scripts/              # 启动、停止、安装与更新脚本
├── systemd/              # systemd 服务单元模板
├── docs/                 # 调参参考说明
└── tests/                # Python 单元测试（无需摄像头硬件）
```

## 快速开始

> 以下步骤以树莓派 5（Raspberry Pi OS 64-bit / Python 3.10+）为例，其他树莓派或 USB 摄像头环境可能需要调整采集代码。

### 1. 准备系统依赖与 Python 环境

```bash
# 安装树莓派摄像头与 Node.js 相关系统依赖
sudo apt install -y libcap-dev python3-libcamera nodejs

# 安装 uv 并同步 Python 依赖（默认使用 PyTorch CPU 版本）
uv sync
```

下载 YOLO 模型文件（默认使用 `yolov8n.pt`）放到 `models/` 目录：

```bash
mkdir -p models
# 例如从 Ultralytics 官方发布页下载 yolov8n.pt 放入 models/yolov8n.pt
```

### 2. 准备配置文件与环境变量

```bash
cp config/config.example.yaml config/config.yaml
cp .env.example .env
```

- 编辑 `config/config.yaml`：按注释填齐摄像头、检测阈值、R2 存储桶与控制通道等配置（若不需要推送功能，将 `push.enabled` 设为 `false` 即可）。程序启动时会做完整校验，缺少必填项会直接提示，不隐式使用默认值。
- 编辑 `.env`：填入 `R2_ACCESS_KEY`、`R2_SECRET_KEY`、`CONTROL_API_KEY` 等敏感密钥。

### 3. 运行检测程序与控制服务

```bash
# 启动检测主程序（需以模块方式运行）
uv run python -m src.main

# 指定配置文件路径
uv run python -m src.main -c config/config.yaml
```

长期运行建议交由 `systemd` 托管：参考 `systemd/cat-detector.service` 与 `systemd/cat-detector-control.service`，将其中的用户名和项目路径修改为你自己的实际环境后安装启用。

### 4. 部署 Cloudflare Web Worker

1. 在 Cloudflare 控制台创建一个私有 **R2 存储桶**（以及具有读写权限的 R2 API Token）和一个 **KV Namespace**（用于登录防暴力破解与后备通道指令槽）。
2. 修改 `workers/web/wrangler.toml` 中的 `bucket_name` 与 KV `id`。
3. 安装依赖并部署：

```bash
cd workers/web && npm install && npm run deploy
```

4. 使用 `npx wrangler secret put <KEY>` 配置必要 Secrets：
   - `JWT_SECRET`
   - `WEB_PASSWORD`
   - `CONTROL_API_KEY`
   - `CONTROL_TUNNEL_URL`（如启用远程控制与实时画面）
5. 如需远程控制和按需实时画面，可在树莓派安装 `cloudflared` 并配置 Cloudflare Tunnel 指向本机控制服务端口（默认 `8080`）。

## 运行测试

单元测试不依赖摄像头或云端服务，可在普通开发机直接运行：

```bash
# Python 测试
uv run pytest -q

# Workers 测试
cd workers/shared && npm install && npm test
cd ../web && npm install && npm test
```

## 许可证与致谢

- 本项目采用 **[GNU Affero General Public License v3.0 (AGPL-3.0)](LICENSE)** 协议开源。
- 视觉检测依赖 [Ultralytics](https://github.com/ultralytics/ultralytics)（AGPL-3.0）、PyTorch、OpenCV 与 Picamera2 / libcamera。
- `config/imx219-tuning.json` 基于 Raspberry Pi / libcamera 提供的 `imx219.json` 调参文件修改而来（BSD-2-Clause）。
