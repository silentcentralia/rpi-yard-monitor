"""待处理队列测试"""

import json
from datetime import datetime

from src.storage.pending_queue import PendingQueue


class TestTaskFiles:
    def test_same_second_tasks_do_not_collide(self, tmp_path):
        queue = PendingQueue(tmp_path)
        timestamp = datetime(2026, 9, 11, 12, 0, 0)
        later = timestamp.replace(microsecond=500000)

        first = queue.add_upload_task(tmp_path / "a.jpg", "cat", 0.9, timestamp)
        second = queue.add_upload_task(tmp_path / "b.jpg", "cat", 0.9, later)

        assert first != second
        assert len(queue.get_pending_tasks()) == 2
        assert second.exists()

    def test_upload_and_push_tasks_are_distinct(self, tmp_path):
        queue = PendingQueue(tmp_path)
        timestamp = datetime(2026, 9, 11, 12, 0, 0)

        queue.add_upload_task(tmp_path / "a.jpg", "cat", 0.9, timestamp)
        queue.add_push_task(tmp_path / "a.jpg", "cat", 0.9, timestamp, image_key="k")

        assert len(queue.get_pending_tasks("upload")) == 1
        assert len(queue.get_pending_tasks("push")) == 1

    def test_task_roundtrip_fields(self, tmp_path):
        queue = PendingQueue(tmp_path)
        timestamp = datetime(2026, 9, 11, 12, 0, 0)
        task_file = queue.add_push_task(
            tmp_path / "a.jpg", "person", 0.75, timestamp, image_key="detections/x.jpg"
        )

        task = json.loads(task_file.read_text())

        assert task["type"] == "push"
        assert task["target"] == "person"
        assert task["confidence"] == 0.75
        assert task["image_key"] == "detections/x.jpg"
        assert task["retries"] == 0


class TestRetries:
    def test_increment_and_read_retry_count(self, tmp_path):
        queue = PendingQueue(tmp_path)
        task_file = queue.add_upload_task(
            tmp_path / "a.jpg", "cat", 0.9, datetime(2026, 9, 11, 12, 0, 0)
        )

        assert queue.get_retry_count(task_file) == 0
        assert queue.increment_retry(task_file) == 1
        assert queue.increment_retry(task_file) == 2
        assert queue.get_retry_count(task_file) == 2

    def test_cleanup_expired_tasks(self, tmp_path):
        queue = PendingQueue(tmp_path)
        timestamp = datetime(2026, 9, 11, 12, 0, 0)

        exhausted = queue.add_upload_task(tmp_path / "a.jpg", "cat", 0.9, timestamp)
        fresh = queue.add_upload_task(
            tmp_path / "b.jpg", "cat", 0.9, timestamp.replace(microsecond=1)
        )

        for _ in range(30):
            queue.increment_retry(exhausted)

        assert queue.cleanup_expired_tasks(max_retries=30) == 1
        assert not exhausted.exists()
        assert fresh.exists()

    def test_cleanup_removes_unreadable_task_files(self, tmp_path):
        """掉电写坏的 0 字节任务文件必须被清掉，否则每轮都会重复报错"""
        queue = PendingQueue(tmp_path)
        corrupt = queue.pending_path / "upload_2026-05-09_14-15-16_cat.json"
        corrupt.write_text("")
        truncated = queue.pending_path / "push_2026-05-11_17-18-37_cat.json"
        truncated.write_text('{"type": "push", "retries"')

        assert queue.cleanup_expired_tasks(max_retries=30) == 2
        assert not corrupt.exists()
        assert not truncated.exists()

    def test_cleanup_keeps_parseable_tasks(self, tmp_path):
        queue = PendingQueue(tmp_path)
        valid = queue.add_upload_task(
            tmp_path / "a.jpg", "cat", 0.9, datetime(2026, 9, 11, 12, 0, 0)
        )

        assert queue.cleanup_expired_tasks(max_retries=30) == 0
        assert valid.exists()

    def test_remove_task(self, tmp_path):
        queue = PendingQueue(tmp_path)
        task_file = queue.add_upload_task(
            tmp_path / "a.jpg", "cat", 0.9, datetime(2026, 9, 11, 12, 0, 0)
        )

        queue.remove_task(task_file)

        assert not task_file.exists()
        assert queue.get_pending_tasks() == []
