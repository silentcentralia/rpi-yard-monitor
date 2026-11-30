"""控制服务模块

提供 HTTP API 供 Worker 通过 Cloudflare Tunnel 远程控制检测进程。
"""

import hmac
import json
import os
import signal
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import yaml

from ..utils.logger import get_logger
from ..utils.realtime import (
    LATEST_IMAGE_FILENAME,
    LATEST_META_FILENAME,
    REALTIME_DIR,
)
from ..utils.system_metrics import collect_system_metrics
from .fallback import FallbackPoller, load_settings

# systemd 服务名称
SERVICE_NAME = "cat-detector"

# 默认配置文件路径
DEFAULT_CONFIG_PATH = "config/config.yaml"

# 请求体大小上限（配置更新请求很小，避免被超大 body 拖垮）
MAX_REQUEST_BODY = 64 * 1024

# 拒绝超大请求前最多丢弃多少字节，避免客户端收到连接重置而不是 413
MAX_DRAIN_BODY = 1024 * 1024

# 检测类别（detection.targets）的固定顺序。写配置时按这个顺序重建列表，
# 开关来回拨几次配置也不会有无谓的差异。
TARGET_ORDER = ("cat", "person")

# 类别开关：面板上的「猫 / 人」勾选框对应的字段名
TARGET_FLAGS = {"cat_enabled": "cat", "person_enabled": "person"}


class ControlHandler(BaseHTTPRequestHandler):
    """控制请求处理器"""

    # 单次请求的读写超时（秒），避免慢客户端长期占用线程
    timeout = 30

    # API Key 验证（从环境变量读取）
    API_KEY: Optional[str] = None
    # 配置文件路径
    CONFIG_PATH: str = DEFAULT_CONFIG_PATH

    # 最新帧允许陈旧的最长时间（秒）。检测进程按 realtime_upload_interval
    # 写本地实时帧，超过这个阈值就当作检测进程已停写、不再往外提供（Worker
    # 会退回 R2 兜底）。启动时按配置里的写入间隔计算，读不出来时用保守值。
    FRAME_MAX_AGE: float = 300.0

    def log_message(self, format: str, *args) -> None:
        """使用项目 logger"""
        logger = get_logger()
        logger.debug(f"Control service: {format % args}")

    def _verify_auth(self) -> bool:
        """验证 API Key"""
        auth_header = self.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            return False

        token = auth_header[7:]
        if not self.API_KEY:
            return False

        # 常量时间比较（防止时序攻击）
        return hmac.compare_digest(token, self.API_KEY)

    def _send_json(self, data: dict, status: int = 200) -> None:
        """发送 JSON 响应"""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(data, ensure_ascii=False).encode())

    def _send_error(
        self,
        message: str,
        error: Exception | None = None,
        status: int = 500,
    ) -> None:
        """记录内部错误并返回通用错误信息（不向调用方泄露内部细节）"""
        logger = get_logger()
        logger.error(f"{message}: {error}" if error else message)
        self._send_json({"error": message}, status)

    def _read_json_body(self) -> Optional[dict]:
        """读取并解析请求体（超过上限时返回 None）"""
        try:
            content_length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            content_length = 0

        if content_length > MAX_REQUEST_BODY:
            if content_length > MAX_DRAIN_BODY:
                # 请求体过大，直接断开，不再读取
                self.close_connection = True
            else:
                self._drain_body(content_length)

            self._send_json({"error": "Request body too large"}, 413)
            return None

        try:
            return json.loads(self.rfile.read(content_length) or b"{}")
        except (ValueError, UnicodeDecodeError):
            self._send_json({"error": "Invalid JSON body"}, 400)
            return None

    def _drain_body(self, content_length: int) -> None:
        """丢弃请求体

        直接响应而不读取 body 会让客户端收到连接重置而不是错误码。
        """
        remaining = content_length
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                break
            remaining -= len(chunk)

    def do_GET(self) -> None:
        """处理 GET 请求"""
        # 验证认证
        if not self._verify_auth():
            self._send_json({"error": "Unauthorized"}, 401)
            return

        path = urlparse(self.path).path

        if path == "/api/status":
            self._handle_status()
        elif path == "/api/config":
            self._handle_get_config()
        elif path == "/api/system":
            self._handle_system()
        elif path == "/api/frame":
            self._handle_frame()
        elif path == "/api/frame-meta":
            self._handle_frame_meta()
        elif path == "/health":
            self._send_json({"status": "ok"})
        else:
            self._send_json({"error": "Not found"}, 404)

    def do_POST(self) -> None:
        """处理 POST 请求"""
        # 验证认证
        if not self._verify_auth():
            self._send_json({"error": "Unauthorized"}, 401)
            return

        path = urlparse(self.path).path

        if path == "/api/start":
            self._handle_start()
        elif path == "/api/stop":
            self._handle_stop()
        elif path == "/api/restart":
            self._handle_restart()
        elif path == "/api/manual-save":
            self._handle_manual_save()
        elif path == "/api/config":
            self._handle_update_config()
        else:
            self._send_json({"error": "Not found"}, 404)

    def _handle_frame(self) -> None:
        """提供最新实时帧（JPEG 字节）

        面板打开时 Web Worker 经隧道从这里现拉最新帧，不再依赖树莓派定时
        上传 R2。检测进程停写（文件陈旧或不存在）时返回 404，Worker 收到
        非 2xx 会退回 R2 里最后一张真正看过的图。
        """
        self._serve_realtime_file(LATEST_IMAGE_FILENAME, "image/jpeg")

    def _handle_frame_meta(self) -> None:
        """提供最新实时帧的拍摄参数摘要（JSON）

        与 /api/frame 配套：latest.json 挨着 latest.jpg，描述的一定是同一帧。
        """
        self._serve_realtime_file(
            LATEST_META_FILENAME, "application/json; charset=utf-8"
        )

    def _serve_realtime_file(self, filename: str, content_type: str) -> None:
        """读取并返回实时帧中转文件

        文件不存在或陈旧（检测进程已停写）时返回 404，让 Worker 降级到 R2。
        读取失败返回 500 而不是悄悄吐空内容，本地读写失败往往是系统级问题。
        """
        path = REALTIME_DIR / filename
        if not path.is_file():
            self._send_json({"error": "Realtime frame not available"}, 404)
            return

        try:
            age = time.time() - path.stat().st_mtime
        except OSError as e:
            self._send_error("Failed to read realtime frame", e)
            return

        if age > self.FRAME_MAX_AGE:
            self._send_json({"error": "Realtime frame stale"}, 404)
            return

        try:
            data = path.read_bytes()
        except OSError as e:
            self._send_error("Failed to read realtime frame", e)
            return

        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        # 实时帧是现拉的，禁止一切缓存，面板每次刷新都要拿到最新
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _handle_status(self) -> None:
        """获取服务状态"""
        try:
            result = subprocess.run(
                ["systemctl", "is-active", SERVICE_NAME],
                capture_output=True,
                text=True,
                timeout=5,
            )
            active = result.stdout.strip() == "active"

            # 获取更多信息
            if active:
                info_result = subprocess.run(
                    ["systemctl", "show", SERVICE_NAME, "--property=ActiveState,MainPID,Uptime"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                info = {}
                for line in info_result.stdout.strip().split("\n"):
                    if "=" in line:
                        key, value = line.split("=", 1)
                        info[key] = value

                self._send_json({
                    "active": True,
                    "pid": info.get("MainPID", "unknown"),
                    "uptime": info.get("Uptime", "unknown"),
                })
            else:
                self._send_json({"active": False, "state": result.stdout.strip()})

        except subprocess.TimeoutExpired:
            self._send_error("Timeout querying service status")
        except Exception as e:
            self._send_error("Failed to query service status", e)

    def _handle_system(self) -> None:
        """获取系统监控指标（当前值，不做历史记录）"""
        try:
            self._send_json(collect_system_metrics())
        except Exception as e:
            self._send_error("Failed to collect system metrics", e)

    def _handle_start(self) -> None:
        """启动服务"""
        try:
            result = subprocess.run(
                ["sudo", "systemctl", "start", SERVICE_NAME],
                capture_output=True,
                text=True,
                timeout=10,
            )

            if result.returncode == 0:
                self._send_json({"success": True, "message": "Service started"})
            else:
                self._send_json({
                    "success": False,
                    "error": result.stderr.strip() or "Failed to start service",
                }, 500)

        except Exception as e:
            self._send_error("Failed to start service", e)

    def _handle_stop(self) -> None:
        """停止服务"""
        try:
            result = subprocess.run(
                ["sudo", "systemctl", "stop", SERVICE_NAME],
                capture_output=True,
                text=True,
                timeout=10,
            )

            if result.returncode == 0:
                self._send_json({"success": True, "message": "Service stopped"})
            else:
                self._send_json({
                    "success": False,
                    "error": result.stderr.strip() or "Failed to stop service",
                }, 500)

        except Exception as e:
            self._send_error("Failed to stop service", e)

    def _handle_restart(self) -> None:
        """重启服务"""
        try:
            result = subprocess.run(
                ["sudo", "systemctl", "restart", SERVICE_NAME],
                capture_output=True,
                text=True,
                timeout=15,
            )

            if result.returncode == 0:
                self._send_json({"success": True, "message": "Service restarted"})
            else:
                self._send_json({
                    "success": False,
                    "error": result.stderr.strip() or "Failed to restart service",
                }, 500)

        except Exception as e:
            self._send_error("Failed to restart service", e)

    def _handle_manual_save(self) -> None:
        """请求检测进程保存当前画面

        控制服务只能确认信号送达：存图和上传由检测进程异步完成，结果不经过这里，
        面板靠刷新记录来确认。所以检测进程没在跑时必须明确报错，不能回一个「成功」
        让用户对着一个永远不会出现的记录等。

        Returns:
            None
        """
        try:
            pid = self._get_detector_pid()
        except subprocess.TimeoutExpired:
            self._send_error("Timeout querying service status")
            return
        except Exception as e:
            self._send_error("Failed to query service status", e)
            return

        if pid <= 0:
            self._send_json({"success": False, "error": "检测进程未运行"}, 409)
            return

        try:
            os.kill(pid, signal.SIGUSR1)
        except ProcessLookupError:
            # PID 是刚查出来的，但进程可能正好在这一刻退出了
            self._send_json({"success": False, "error": "检测进程未运行"}, 409)
            return
        except Exception as e:
            self._send_error("Failed to request manual save", e)
            return

        get_logger().info(f"Sent SIGUSR1 to detector process (PID {pid})")
        self._send_json({"success": True, "message": "已请求保存当前画面"})

    def _get_detector_pid(self) -> int:
        """取检测进程的 PID

        Returns:
            PID，进程没在跑时为 0

        Raises:
            subprocess.TimeoutExpired: 查询 systemd 超时
        """
        result = subprocess.run(
            ["systemctl", "show", SERVICE_NAME, "--property=MainPID"],
            capture_output=True,
            text=True,
            timeout=5,
        )

        for line in result.stdout.strip().split("\n"):
            if line.startswith("MainPID="):
                try:
                    return int(line.split("=", 1)[1] or 0)
                except ValueError:
                    return 0

        return 0

    def _handle_get_config(self) -> None:
        """获取当前配置"""
        try:
            config_path = Path(self.CONFIG_PATH)
            if not config_path.exists():
                self._send_json({"error": "Config file not found"}, 500)
                return

            with open(config_path, "r") as f:
                config = yaml.safe_load(f) or {}

            # 提取相关配置并转换为 UI 友好格式。这里也不设兜底值：面板摆出一份
            # 代码里写死的默认值，用户会以为那就是树莓派当前的实际参数。读不到
            # 就报错，让面板明说读不出来（配置本身必须完整，见 load_config）
            det_config = config["detection"]
            thresholds = det_config["thresholds"]
            targets = det_config["targets"]
            r2_config = config["r2"]
            web_config = config["web"]

            # 转换为 UI 友好格式。运动阈值按千分比（‰）给：实际量级是 0.002，
            # 按百分比取整会显示成 0，用户在面板上保存一次就把阈值写成 0
            result = {
                "cat_confidence": int(thresholds["cat"] * 100),
                "person_confidence": int(thresholds["person"] * 100),
                "motion_threshold": int(round(det_config["motion_threshold"] * 1000)),
                "cooldown_seconds": det_config["cooldown_seconds"],
                "upload_interval": r2_config["realtime_upload_interval"],
                "web_refresh_interval": web_config["refresh_interval"],
                "cat_enabled": "cat" in targets,
                "person_enabled": "person" in targets,
            }

            self._send_json(result)

        except Exception as e:
            self._send_error("Failed to read config", e)

    def _handle_update_config(self) -> None:
        """更新配置"""
        try:
            updates = self._read_json_body()
            if updates is None:
                return
            if not isinstance(updates, dict):
                self._send_json({"error": "Invalid request body"}, 400)
                return

            # 验证参数范围（参数名 -> (最小值, 最大值)）
            bounds = {
                "cat_confidence": (0, 100),
                "person_confidence": (0, 100),
                "motion_threshold": (0, 100),
                "cooldown_seconds": (0, 300),
                "upload_interval": (5, 300),
                "web_refresh_interval": (1, 30),
            }

            errors = []
            for key, (low, high) in bounds.items():
                if key not in updates:
                    continue

                value = updates[key]
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    errors.append(f"{key} must be a number")
                elif not low <= value <= high:
                    errors.append(f"{key} must be {low}-{high}")

            # 类别开关只收布尔量：1/0 或 "true" 混进来会让 targets 的读写两边
            # 对同一个配置给出不同解释
            for key in TARGET_FLAGS:
                if key in updates and not isinstance(updates[key], bool):
                    errors.append(f"{key} must be true or false")

            if errors:
                self._send_json({"success": False, "errors": errors}, 400)
                return

            # 读取现有配置
            config_path = Path(self.CONFIG_PATH)
            if not config_path.exists():
                self._send_json({"error": "Config file not found"}, 500)
                return

            with open(config_path, "r") as f:
                config = yaml.safe_load(f) or {}

            # 更新配置。整份读进来改完再写回，只动请求里点名的键：面板只认识
            # 它那几个开关，其余项（inference_interval、network.* 之类）原样留着
            det_config = config["detection"]
            thresholds = det_config["thresholds"]

            if "cat_confidence" in updates:
                thresholds["cat"] = updates["cat_confidence"] / 100
            if "person_confidence" in updates:
                thresholds["person"] = updates["person_confidence"] / 100
            if "motion_threshold" in updates:
                det_config["motion_threshold"] = updates["motion_threshold"] / 1000
            if "cooldown_seconds" in updates:
                det_config["cooldown_seconds"] = updates["cooldown_seconds"]

            # 类别开关：以现有 targets 为底，只改请求里点名的那几个
            if any(key in updates for key in TARGET_FLAGS):
                enabled = {name: name in det_config["targets"] for name in TARGET_ORDER}
                for key, name in TARGET_FLAGS.items():
                    if key in updates:
                        enabled[name] = updates[key]
                det_config["targets"] = [n for n in TARGET_ORDER if enabled[n]]

            r2_config = config["r2"]
            if "upload_interval" in updates:
                r2_config["realtime_upload_interval"] = updates["upload_interval"]

            web_config = config["web"]
            if "web_refresh_interval" in updates:
                web_config["refresh_interval"] = updates["web_refresh_interval"]

            # 写入配置文件（保持键顺序，但 YAML 注释不会被保留）
            with open(config_path, "w") as f:
                yaml.dump(
                    config,
                    f,
                    default_flow_style=False,
                    allow_unicode=True,
                    sort_keys=False,
                )

            # 发送 SIGHUP 信号给检测进程（热重载）
            self._send_reload_signal()

            self._send_json({
                "success": True,
                "message": "配置已保存，服务已重载",
            })

        except Exception as e:
            self._send_error("Failed to update config", e)

    def _send_reload_signal(self) -> None:
        """发送 SIGHUP 信号给检测进程"""
        try:
            pid = self._get_detector_pid()
            if pid > 0:
                os.kill(pid, signal.SIGHUP)
                logger = get_logger()
                logger.info(f"Sent SIGHUP to detector process (PID {pid})")

        except Exception as e:
            logger = get_logger()
            logger.warning(f"Failed to send SIGHUP: {e}")


def _frame_max_age(config_path: str) -> float:
    """按配置里的写入间隔计算「最新帧新鲜度」阈值（秒）

    检测进程每 realtime_upload_interval 秒写一次本地实时帧；陈旧时间超过
    这个阈值（留 3 倍余量）就当作检测进程已停写。配置文件缺失或字段异常时
    返回保守值，保证服务还能启动。

    Args:
        config_path: 配置文件路径

    Returns:
        最新帧允许的最大陈旧秒数
    """
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}
        interval = float(config["r2"]["realtime_upload_interval"])
    except Exception:
        return 300.0
    return max(interval * 3, 30.0)


def run_control_server(
    port: int = 8080,
    api_key: Optional[str] = None,
    config_path: str = DEFAULT_CONFIG_PATH,
) -> None:
    """运行控制服务

    Args:
        port: 监听端口
        api_key: API Key（用于验证请求）
        config_path: 配置文件路径
    """
    ControlHandler.API_KEY = api_key
    ControlHandler.CONFIG_PATH = config_path
    # 新鲜度阈值跟着检测进程的实际写入间隔走（留 3 倍余量），比固定值稳
    ControlHandler.FRAME_MAX_AGE = _frame_max_age(config_path)

    logger = get_logger()

    # 后备通道：隧道断开时唯一的控制手段，所以跟控制服务同生共死
    settings = load_settings(config_path)
    poller = FallbackPoller(
        worker_url=settings["worker_url"],
        api_key=api_key or "",
        interval=settings["interval"],
    )
    poller.start()

    server = ThreadingHTTPServer(("127.0.0.1", port), ControlHandler)
    logger.info(f"Control server started on port {port}")

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Control server stopping...")
        server.shutdown()
    finally:
        poller.stop()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Control Service")
    parser.add_argument("--port", type=int, default=8080, help="Listen port")
    parser.add_argument(
        "--api-key",
        default=os.environ.get("CONTROL_API_KEY"),
        help="API Key for authentication",
    )
    parser.add_argument(
        "--config",
        default=DEFAULT_CONFIG_PATH,
        help="Configuration file path",
    )
    args = parser.parse_args()

    if not args.api_key:
        print("Error: API Key required (set CONTROL_API_KEY or use --api-key)")
        exit(1)

    run_control_server(port=args.port, api_key=args.api_key, config_path=args.config)