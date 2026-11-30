"""待处理任务队列模块

用于缓存上传/推送失败的任务，网络恢复后重试。
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..utils.logger import get_logger


class PendingQueue:
    """待处理任务队列

    任务以 JSON 文件形式存储在 /data/pending/ 目录下。
    """

    def __init__(self, base_path: Path | str = "/data"):
        """
        Args:
            base_path: 数据存储根目录
        """
        self.base_path = Path(base_path)
        self.pending_path = self.base_path / "pending"
        self.logger = get_logger()

        # 确保目录存在
        self.pending_path.mkdir(parents=True, exist_ok=True)

    def add_upload_task(
        self,
        image_path: Path,
        target: str,
        confidence: float,
        timestamp: datetime,
        task_type: str = "upload",
    ) -> Path:
        """添加上传任务到队列

        Args:
            image_path: 本地图像路径
            target: 检测目标（cat/person）
            confidence: 置信度
            timestamp: 检测时间戳
            task_type: 任务类型。补传时按它决定要不要顺带推送，所以手动保存的
                记录用单独的 "manual"，不会在补传成功后弹出一条 Telegram 通知

        Returns:
            任务文件路径
        """
        task_data = {
            "type": task_type,
            "image_path": str(image_path),
            "target": target,
            "confidence": confidence,
            "timestamp": timestamp.isoformat(),
            "retries": 0,
            "created_at": datetime.now().isoformat(),
        }

        # 任务文件名：upload_时间戳_目标.json
        task_file = self._task_file_path(task_type, target, timestamp)

        self._write_task(task_file, task_data)
        self.logger.info(f"Added upload task to queue: {task_file.name}")

        return task_file

    def add_push_task(
        self,
        image_path: Path,
        target: str,
        confidence: float,
        timestamp: datetime,
        image_key: Optional[str] = None,
    ) -> Path:
        """添加推送任务到队列

        Args:
            image_path: 本地图像路径
            target: 检测目标（cat/person）
            confidence: 置信度
            timestamp: 检测时间戳
            image_key: R2 图像 key（如果上传成功但推送失败）

        Returns:
            任务文件路径
        """
        task_data = {
            "type": "push",
            "image_path": str(image_path),
            "target": target,
            "confidence": confidence,
            "timestamp": timestamp.isoformat(),
            "image_key": image_key,
            "retries": 0,
            "created_at": datetime.now().isoformat(),
        }

        task_file = self._task_file_path("push", target, timestamp)

        self._write_task(task_file, task_data)
        self.logger.info(f"Added push task to queue: {task_file.name}")

        return task_file

    def get_pending_tasks(self, task_type: Optional[str] = None) -> list[dict]:
        """获取待处理任务列表

        Args:
            task_type: 筛选任务类型（upload/push），None 表示全部

        Returns:
            任务列表（包含 task_file_path 字段）
        """
        tasks = []

        for task_file in self.pending_path.glob("*.json"):
            try:
                task_data = self._read_task(task_file)
                task_data["task_file_path"] = task_file

                if task_type is None or task_data["type"] == task_type:
                    tasks.append(task_data)
            except Exception as e:
                self.logger.warning(f"Failed to read task file {task_file}: {e}")

        # 按创建时间排序（旧任务优先）
        tasks.sort(key=lambda t: t.get("created_at", ""))

        return tasks

    def remove_task(self, task_file: Path) -> None:
        """删除任务文件

        Args:
            task_file: 任务文件路径
        """
        try:
            task_file.unlink()
            self.logger.debug(f"Removed task file: {task_file.name}")
        except Exception as e:
            self.logger.warning(f"Failed to remove task file {task_file}: {e}")

    def increment_retry(self, task_file: Path) -> int:
        """增加重试次数

        Args:
            task_file: 任务文件路径

        Returns:
            新的重试次数
        """
        task_data = self._read_task(task_file)
        task_data["retries"] = task_data.get("retries", 0) + 1
        task_data["last_retry_at"] = datetime.now().isoformat()

        self._write_task(task_file, task_data)

        return task_data["retries"]

    def get_retry_count(self, task_file: Path) -> int:
        """获取重试次数

        Args:
            task_file: 任务文件路径

        Returns:
            重试次数
        """
        task_data = self._read_task(task_file)
        return task_data.get("retries", 0)

    def cleanup_expired_tasks(self, max_retries: int = 30) -> int:
        """清理超过最大重试次数的任务

        Args:
            max_retries: 最大重试次数

        Returns:
            清理的任务数量
        """
        cleaned = 0

        for task_file in self.pending_path.glob("*.json"):
            try:
                retries = self.get_retry_count(task_file)
            except (OSError, ValueError) as e:
                # 解析不出来的任务文件是坏数据（多半是写盘时掉电留下的空文件），
                # 没有恢复价值；不删掉的话每轮重试都会重复读取并报错。
                self.logger.warning(
                    f"Removing unreadable task file {task_file.name}: {e}"
                )
                self.remove_task(task_file)
                cleaned += 1
                continue

            if retries >= max_retries:
                self.remove_task(task_file)
                cleaned += 1
                self.logger.warning(
                    f"Removed task exceeding max retries: {task_file.name}"
                )

        if cleaned > 0:
            self.logger.info(f"Cleaned {cleaned} expired tasks from queue")

        return cleaned

    def _task_file_path(
        self,
        task_type: str,
        target: str,
        timestamp: datetime,
    ) -> Path:
        """构造任务文件路径

        文件名包含微秒，避免同一秒内的多次检测互相覆盖。
        """
        time_str = timestamp.strftime("%Y-%m-%d_%H-%M-%S_%f")
        return self.pending_path / f"{task_type}_{time_str}_{target}.json"

    def _write_task(self, task_file: Path, task_data: dict) -> None:
        """写入任务文件"""
        with open(task_file, "w", encoding="utf-8") as f:
            json.dump(task_data, f, ensure_ascii=False, indent=2)

    def _read_task(self, task_file: Path) -> dict:
        """读取任务文件"""
        with open(task_file, "r", encoding="utf-8") as f:
            return json.load(f)