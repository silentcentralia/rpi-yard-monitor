"""推送客户端模块"""

import requests
from datetime import datetime
from typing import Optional

from ..utils.config_loader import get_push_api_key
from ..utils.logger import get_logger


class PushClient:
    """推送请求客户端"""

    def __init__(
        self,
        worker_url: str,
        api_key: Optional[str] = None,
    ):
        """
        Args:
            worker_url: Workers 基础 URL（不包含 /api/push）
            api_key: API Key（如果不提供，从环境变量获取）
        """
        self.worker_url = worker_url.rstrip("/")
        self.api_key = api_key or get_push_api_key()
        self.logger = get_logger()

    def push_detection(
        self,
        target: str,
        confidence: float,
        image_key: str,
        timestamp: datetime,
    ) -> bool:
        """推送检测通知

        Args:
            target: 检测目标（cat/person）
            confidence: 置信度
            image_key: R2 图像 key
            timestamp: 时间戳

        Returns:
            True 如果推送成功
        """
        payload = {
            "target": target,
            "confidence": confidence,
            "image_key": image_key,
            "timestamp": timestamp.isoformat(),
        }

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        try:
            response = requests.post(
                f"{self.worker_url}/api/push",
                json=payload,
                headers=headers,
                timeout=10,
            )

            if response.status_code == 200:
                result = response.json()
                self.logger.info(
                    f"Push succeeded: {target} ({confidence:.0%}) - message_id: {result.get('message_id')}"
                )
                return True
            else:
                self.logger.error(
                    f"Push failed: status {response.status_code}, {response.text}"
                )
                return False

        except requests.RequestException as e:
            self.logger.error(f"Push request failed: {e}")
            return False