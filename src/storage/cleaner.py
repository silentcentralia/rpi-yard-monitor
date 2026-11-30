"""自动清理模块"""

from datetime import datetime, timedelta
from pathlib import Path

from ..utils.logger import get_logger


class StorageCleaner:
    """存储清理器"""

    def __init__(
        self,
        detections_path: Path,
        retention_days: int = 7,
        cleanup_hour: int = 3,
    ):
        """
        Args:
            detections_path: 检测图像目录
            retention_days: 保留天数
            cleanup_hour: 清理执行时间（小时）
        """
        self.detections_path = detections_path
        self.retention_days = retention_days
        self.cleanup_hour = cleanup_hour
        self.logger = get_logger()

    def cleanup(self) -> int:
        """执行清理

        Returns:
            删除的日期目录数量
        """
        if not self.detections_path.exists():
            return 0

        self.logger.info("Starting storage cleanup...")

        cutoff_date = datetime.now() - timedelta(days=self.retention_days)
        cutoff_str = cutoff_date.strftime("%Y-%m-%d")

        removed_count = 0
        for date_dir in self.detections_path.iterdir():
            if not date_dir.is_dir():
                continue

            # 检查目录名是否为日期格式
            dir_name = date_dir.name
            if not self._is_date_dir(dir_name):
                continue

            # 比较日期
            if dir_name < cutoff_str:
                self._remove_dir(date_dir)
                removed_count += 1

        self.logger.info(f"Cleanup completed: removed {removed_count} date directories")

        return removed_count

    def seconds_until_next_run(self, now: datetime | None = None) -> float:
        """距离下一次定时清理的秒数

        Args:
            now: 当前时间（默认取系统时间，便于测试注入）

        Returns:
            距离下一个 cleanup_hour 整点的秒数
        """
        now = now or datetime.now()
        next_run = now.replace(
            hour=self.cleanup_hour, minute=0, second=0, microsecond=0
        )

        if next_run <= now:
            next_run += timedelta(days=1)

        return (next_run - now).total_seconds()

    def _is_date_dir(self, name: str) -> bool:
        """检查是否为日期格式目录名"""
        try:
            datetime.strptime(name, "%Y-%m-%d")
            return True
        except ValueError:
            return False

    def _remove_dir(self, dir_path: Path) -> None:
        """删除目录及其内容"""
        file_count = len(list(dir_path.glob("*")))
        for file in dir_path.glob("*"):
            try:
                file.unlink()
            except OSError as e:
                self.logger.warning(f"Failed to remove file {file}: {e}")

        try:
            dir_path.rmdir()
            self.logger.debug(f"Removed directory {dir_path} ({file_count} files)")
        except OSError as e:
            self.logger.warning(f"Failed to remove directory {dir_path}: {e}")
