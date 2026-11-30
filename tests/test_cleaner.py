"""存储清理器测试"""

from datetime import datetime, timedelta

from src.storage.cleaner import StorageCleaner


def _make_date_dir(base_path, days_ago: int):
    date = (datetime.now() - timedelta(days=days_ago)).strftime("%Y-%m-%d")
    date_dir = base_path / date
    date_dir.mkdir(parents=True, exist_ok=True)
    (date_dir / "12-00-00_cat.jpg").write_bytes(b"x")
    return date_dir


class TestSecondsUntilNextRun:
    def test_returns_time_later_today(self):
        cleaner = StorageCleaner(detections_path=None, cleanup_hour=3)
        now = datetime(2026, 9, 11, 1, 0, 0)

        # 01:00 -> 当天 03:00，共 2 小时
        assert cleaner.seconds_until_next_run(now) == 2 * 60 * 60

    def test_rolls_over_to_next_day(self):
        cleaner = StorageCleaner(detections_path=None, cleanup_hour=3)
        now = datetime(2026, 9, 11, 4, 30, 0)

        # 已过 03:00 -> 次日 03:00
        assert cleaner.seconds_until_next_run(now) == 22.5 * 60 * 60

    def test_exact_hour_rolls_over(self):
        cleaner = StorageCleaner(detections_path=None, cleanup_hour=3)
        now = datetime(2026, 9, 11, 3, 0, 0)

        # 正好在清理时刻，下一次应为次日
        assert cleaner.seconds_until_next_run(now) == 24 * 60 * 60


class TestCleanup:
    def test_removes_only_expired_date_dirs(self, tmp_path):
        detections = tmp_path / "detections"
        expired = _make_date_dir(detections, days_ago=10)
        kept = _make_date_dir(detections, days_ago=1)
        boundary = _make_date_dir(detections, days_ago=7)

        cleaner = StorageCleaner(detections_path=detections, retention_days=7)
        removed = cleaner.cleanup()

        assert removed == 1
        assert not expired.exists()
        assert kept.exists()
        assert boundary.exists()

    def test_ignores_non_date_directories_and_files(self, tmp_path):
        detections = tmp_path / "detections"
        detections.mkdir()
        other_dir = detections / "notes"
        other_dir.mkdir()
        other_file = detections / "README.txt"
        other_file.write_text("keep me")

        cleaner = StorageCleaner(detections_path=detections, retention_days=7)

        assert cleaner.cleanup() == 0
        assert other_dir.exists()
        assert other_file.exists()

    def test_missing_path_is_noop(self, tmp_path):
        cleaner = StorageCleaner(detections_path=tmp_path / "nope")

        assert cleaner.cleanup() == 0
