"""本地存储管理模块"""

import cv2
from datetime import datetime
from pathlib import Path

from ..utils.logger import get_logger

# 检测图像 JPEG 编码质量
DETECTION_JPEG_QUALITY = 85


class LocalStorage:
    """本地存储管理器"""

    def __init__(
        self,
        base_path: Path | str = "/data",
    ):
        """
        Args:
            base_path: 数据存储根目录
        """
        self.base_path = Path(base_path)
        self.detections_path = self.base_path / "detections"
        self.logs_path = self.base_path / "logs"

        self.logger = get_logger()

        # 确保目录存在
        self._ensure_dirs()

    def _ensure_dirs(self) -> None:
        """确保所有目录存在"""
        self.detections_path.mkdir(parents=True, exist_ok=True)
        self.logs_path.mkdir(parents=True, exist_ok=True)

    def save_detection_image(
        self,
        frame: cv2.typing.MatLike,
        target: str,
        timestamp: datetime,
    ) -> Path:
        """保存检测图像

        Args:
            frame: 标注后的图像帧
            target: 检测目标
            timestamp: 时间戳

        Returns:
            保存的文件路径
        """
        file_path = self.get_detection_path(target, timestamp)
        file_path.parent.mkdir(parents=True, exist_ok=True)

        success = cv2.imwrite(
            str(file_path),
            frame,
            [cv2.IMWRITE_JPEG_QUALITY, DETECTION_JPEG_QUALITY],
        )

        if success:
            self.logger.info(f"Saved detection image: {file_path}")
        else:
            self.logger.warning(f"Failed to save detection image to {file_path}")

        return file_path

    def get_detection_path(
        self,
        target: str,
        timestamp: datetime,
    ) -> Path:
        """构造检测图像保存路径（不写盘）"""
        date_str = timestamp.strftime("%Y-%m-%d")
        time_str = timestamp.strftime("%H-%M-%S")
        return self.detections_path / date_str / f"{time_str}_{target}.jpg"
