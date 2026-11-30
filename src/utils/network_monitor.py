"""网络状态监控模块

检测网络连通性，支持网络恢复事件通知。
"""

from datetime import datetime
from typing import Optional

import requests

from .logger import get_logger


class NetworkMonitor:
    """网络状态监控器

    通过 HTTP 请求检测网络连通性。
    """

    def __init__(
        self,
        check_url: Optional[str] = None,
        timeout: int = 5,
    ):
        """
        Args:
            check_url: 用于检测连通性的 URL（默认使用 Cloudflare R2 endpoint）
            timeout: 请求超时时间（秒）
        """
        # 默认使用 Cloudflare 的公共 endpoint
        self.check_url = check_url or "https://cloudflare.com/cdn-cgi/trace"
        self.timeout = timeout
        self.logger = get_logger()

        # 网络状态追踪
        self._last_online: Optional[datetime] = None
        self._was_offline: bool = False

    def is_online(self) -> bool:
        """检测网络是否在线

        Returns:
            True 如果网络连通
        """
        try:
            # 简单的 HTTP HEAD 请求检测连通性
            response = requests.head(
                self.check_url,
                timeout=self.timeout,
                allow_redirects=True,
            )
            online = response.status_code < 500

            if online:
                self._last_online = datetime.now()
                if self._was_offline:
                    self.logger.info("Network recovered - now online")
                    self._was_offline = False
            else:
                if not self._was_offline:
                    self.logger.warning("Network appears offline (server error)")
                    self._was_offline = True

            return online

        except requests.RequestException as e:
            if not self._was_offline:
                self.logger.warning(f"Network offline: {e}")
                self._was_offline = True
            return False

    def check_recovery(self) -> bool:
        """检测网络是否刚恢复

        Returns:
            True 如果之前离线但现在恢复
        """
        current_online = self.is_online()

        # 如果当前在线且之前是离线状态，说明刚恢复
        if current_online and self._was_offline:
            return True

        return False
