"""后备控制通道

隧道断开时外部无法访问树莓派，这里反过来：树莓派主动轮询 Worker 取指令。
Worker 侧只有一个指令槽，取走即删除，所以同一条指令只会被执行一次。
"""

import os
import subprocess
import threading
from typing import Callable, Optional

import requests
import yaml

from ..utils.logger import get_logger

# 检测服务及其依赖的 systemd 单元
SERVICE_NAME = "cat-detector"
CONTROL_SERVICE = "cat-detector-control"
TUNNEL_SERVICE = "cloudflared"

# 指令白名单：动作 -> (systemctl 子命令, 单元, 成功回执)
#
# 树莓派不信任 Worker 传来的内容，白名单之外的指令一律拒绝执行。
ACTIONS = {
    "start": ("start", SERVICE_NAME, "检测服务已启动"),
    "stop": ("stop", SERVICE_NAME, "检测服务已停止"),
    "restart": ("restart", SERVICE_NAME, "检测服务已重启"),
    "restart-tunnel": ("restart", TUNNEL_SERVICE, "隧道已重启"),
    "restart-control": ("restart", CONTROL_SERVICE, "控制服务已重启"),
}

# 轮询间隔（秒）。指令延迟的上界就是这个值。
#
# 30 分钟是有意为之：后备通道只需要"能用"，不需要"跟手"。但它必须明显小于
# Worker 的 COMMAND_TTL_SECONDS，否则指令会在被取走之前过期，通道静默失效
# （启动后第一次轮询会自查并报错，见 _check_command_ttl）。
DEFAULT_INTERVAL = 1800

# 单次 HTTP 和 systemctl 调用的超时（秒）
DEFAULT_TIMEOUT = 15

# 连续失败时的退避上限（秒），避免网络长时间不通时刷日志
MAX_BACKOFF = 1800


def load_settings(config_path) -> dict:
    """从配置文件读取后备通道设置

    读不出来时返回默认值（worker_url 为空即不启用），不抛异常：
    旧部署的 config.yaml 里没有 control 段，控制服务不能因此起不来。
    """
    defaults = {"worker_url": "", "interval": DEFAULT_INTERVAL}

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f) or {}
    except Exception as e:
        get_logger().warning(f"Fallback settings unreadable: {e}")
        return defaults

    control = config.get("control")
    if not isinstance(control, dict):
        return defaults

    return {
        "worker_url": str(control.get("worker_url") or ""),
        "interval": _positive_int(control.get("poll_interval"), DEFAULT_INTERVAL),
    }


def _positive_int(value, fallback: int) -> int:
    """取正整数，非法值退回默认值"""
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0 else fallback


class FallbackPoller:
    """轮询 Worker 取指令并执行

    线程常驻在控制服务里：网页关掉、隧道断开都不影响它。
    """

    def __init__(
        self,
        worker_url: str,
        api_key: str,
        interval: int = DEFAULT_INTERVAL,
        timeout: int = DEFAULT_TIMEOUT,
        session: Optional[requests.Session] = None,
        runner: Optional[Callable] = None,
    ):
        """
        Args:
            worker_url: Web Worker 地址
            api_key: 与控制服务共用的 API Key
            interval: 轮询间隔（秒）
            timeout: 单次请求超时（秒）
            session: HTTP 会话（测试时注入假对象）
            runner: subprocess.run 替身（测试时注入假对象）
        """
        self.worker_url = worker_url.rstrip("/")
        self.api_key = api_key
        self.interval = interval
        self.timeout = timeout
        self.session = session or requests.Session()
        self.runner = runner or subprocess.run
        self.logger = get_logger()

        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        # 轮询间隔与指令存活时间的比对只需要做一次
        self._ttl_checked = False

    # ---- 对外接口 ----

    @property
    def enabled(self) -> bool:
        """未配置 Worker 地址时不启用（旧配置里没有这一段）"""
        return bool(self.worker_url and self.api_key)

    def poll_once(self) -> Optional[dict]:
        """取一次指令并执行

        Returns:
            执行过的指令，没有指令或取不到时返回 None
        """
        if not self.enabled:
            return None

        payload = self._fetch_response()
        if not isinstance(payload, dict):
            return None

        self._check_command_ttl(payload.get("command_ttl_seconds"))

        command = payload.get("command") or None
        if not command:
            return None

        self.logger.info(f"Fallback command received: {command.get('action')}")
        self.execute(
            command,
            lambda ok, message: self._report(command, ok, message),
        )
        return command

    def execute(self, command: dict, report: Callable[[bool, str], None]) -> None:
        """执行指令

        Args:
            command: Worker 下发的指令
            report: 回执回调 (ok, message)
        """
        action = command.get("action")

        if action != "restart-control":
            self._run_service_action(action, report)
            return

        # 重启会杀掉本进程自己，所以必须先把回执发出去。
        # 顺序反过来的话，systemctl 会先终止我们，回执永远发不出去。
        report(True, "控制服务即将重启")
        self._run_service_action(action, report)

    def start(self) -> None:
        """在后台线程里开始轮询"""
        if self._thread:
            return

        self._thread = threading.Thread(
            target=self.run, name="fallback-poller", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """停止轮询线程"""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=self.timeout)
            self._thread = None

    def run(self) -> None:
        """轮询主循环

        任何异常都不能让它退出：这是隧道断开时唯一的控制手段。
        """
        if not self.enabled:
            self.logger.warning(
                "Fallback poller disabled: control.worker_url is not configured"
            )
            return

        # 日志是事后判断后备通道有没有真的启用过的唯一依据，所以启动就报一次
        self.logger.info(
            f"Fallback poller started: {self.worker_url} every {self.interval}s"
        )

        failures = 0
        while not self._stop.is_set():
            try:
                self.poll_once()
                failures = 0
            except Exception as e:
                failures += 1
                self.logger.error(f"Fallback poll failed ({failures}): {e}")

            # 连续失败时退避，避免网络长时间不通时空转刷日志
            if failures:
                delay = min(self.interval * 2 ** min(failures, 3), MAX_BACKOFF)
            else:
                delay = self.interval
            self._stop.wait(delay)

    # ---- 内部实现 ----

    def _fetch_response(self) -> Optional[dict]:
        """向 Worker 取一次响应（含指令与心跳上报）"""
        try:
            response = self.session.get(
                f"{self.worker_url}/api/fallback/poll",
                params=self._heartbeat(),
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=self.timeout,
            )
        except Exception as e:
            self.logger.debug(f"Fallback poll unreachable: {e}")
            return None

        if response.status_code != 200:
            self.logger.warning(f"Fallback poll returned HTTP {response.status_code}")
            return None

        try:
            return response.json()
        except ValueError as e:
            self.logger.warning(f"Fallback poll returned invalid JSON: {e}")
            return None

    def _check_command_ttl(self, ttl) -> None:
        """轮询间隔一旦不短于指令存活时间，通道就会静默失效

        指令会全部在树莓派来取之前过期：轮询照常返回 200、心跳照写，
        但按哪个按钮都不会有反应。两个值分居 Worker 和树莓派两侧、分属两种
        语言，没法在编译期核对，只能运行时自查一次。
        """
        if self._ttl_checked or not isinstance(ttl, int) or isinstance(ttl, bool):
            # 缺字段是老版本 Worker，不该报错，也不该占掉这次检查机会
            return

        self._ttl_checked = True

        if self.interval >= ttl:
            self.logger.error(
                f"Fallback misconfigured: 轮询间隔 {self.interval}s >= "
                f"指令存活时间 {ttl}s，指令会在被取走之前过期。"
                "请调大 Worker 的 COMMAND_TTL_SECONDS，"
                "或调小 config.yaml 里的 control.poll_interval"
            )

    def _heartbeat(self) -> dict:
        """当前状态，随每次轮询上报给 Worker"""
        return {
            "detector": self._service_state(SERVICE_NAME),
            "tunnel": self._service_state(TUNNEL_SERVICE),
            "pid": str(os.getpid()),
        }

    def _service_state(self, unit: str) -> str:
        """查询 systemd 单元状态（is-active 不需要 root）"""
        try:
            result = self.runner(
                ["systemctl", "is-active", unit],
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
            return result.stdout.strip() or "unknown"
        except Exception:
            return "unknown"

    def _run_service_action(
        self, action: str, report: Callable[[bool, str], None]
    ) -> None:
        """按白名单执行 systemctl 操作"""
        if action not in ACTIONS:
            # Worker 已经被前端限制过了，这里是第二道防线
            report(False, f"未知指令：{action}")
            return

        verb, unit, success_message = ACTIONS[action]

        try:
            result = self.runner(
                ["sudo", "systemctl", verb, unit],
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except Exception as e:
            report(False, f"执行失败：{e}")
            return

        if result.returncode != 0:
            report(False, result.stderr.strip() or f"systemctl {verb} {unit} 失败")
            return

        report(True, success_message)

    def _report(self, command: dict, ok: bool, message: str) -> None:
        """把执行结果回执给 Worker（失败只记日志，不影响轮询）"""
        try:
            self.session.post(
                f"{self.worker_url}/api/fallback/result",
                json={
                    "id": command.get("id"),
                    "action": command.get("action"),
                    "ok": ok,
                    "message": message,
                },
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=self.timeout,
            )
        except Exception as e:
            self.logger.warning(f"Failed to report fallback result: {e}")
