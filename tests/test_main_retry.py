"""主循环行为测试

覆盖缓存任务重试（网络在线时定期重试、离线时跳过、已有 image_key 的
任务不依赖本地文件）、实时帧的本地写入、定时清理线程的调度，
以及检测处理路径上的推送开关与冷却。
"""

import json
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from src.main import CatDetector
from src.storage.pending_queue import PendingQueue
from src.utils.logger import get_logger


class FakeUploader:
    DEFAULT_KEY = "detections/2026-09-11/12-00-00_cat.jpg"

    def __init__(self, fail: bool = False, key: str = DEFAULT_KEY):
        self.fail = fail
        self.key = key
        self.calls = []

    def upload_detection_image(self, image_path, target, confidence, timestamp):
        self.calls.append(str(image_path))
        if self.fail:
            raise RuntimeError("upload failed")
        return self.key


class FakePusher:
    def __init__(self, success: bool = True):
        self.success = success
        self.calls = []

    def push_detection(self, target, confidence, image_key, timestamp):
        self.calls.append(image_key)
        return self.success


class FakeNetworkMonitor:
    def __init__(self, online: bool = True, recovery: bool = False):
        self.online = online
        self.recovery = recovery
        self.online_calls = 0

    def is_online(self) -> bool:
        self.online_calls += 1
        return self.online

    def check_recovery(self) -> bool:
        return self.recovery


class FakeStorage:
    def __init__(self):
        self.saved = []

    def save_detection_image(self, frame, target, timestamp):
        self.saved.append(target)
        return Path(f"/data/detections/fake-{len(self.saved)}-{target}.jpg")


def make_detector(
    tmp_path, uploader=None, pusher=None, monitor=None, storage=None, max_retries=30
):
    """构造只带重试相关依赖的 CatDetector（跳过摄像头/模型初始化）"""
    detector = object.__new__(CatDetector)
    detector.logger = get_logger("cat_detector_test")
    detector.pending_queue = PendingQueue(tmp_path / "data")
    detector.uploader = uploader or FakeUploader()
    detector.pusher = pusher or FakePusher()
    detector.storage = storage or FakeStorage()
    detector.network_monitor = monitor or FakeNetworkMonitor()
    detector.max_retries = max_retries
    detector.network_check_interval = 60
    detector.network_retry_interval = 30
    detector._last_network_check = None
    detector._last_pending_retry = None
    detector.cooldown_seconds = 30
    detector.push_enabled = True
    detector.last_handled_time = {}
    # 实时帧中转目录：真实代码里是 tmpfs（/dev/shm/realtime），测试里隔离到
    # tmp_path 下，避免互相污染
    detector.realtime_dir = tmp_path / "realtime"
    detector.realtime_upload_interval = 10
    detector.last_realtime_upload = None
    return detector


def detect(detector, target: str = "cat", confidence: float = 0.9):
    """走一次检测处理路径（帧内容由替身忽略）"""
    detector._handle_detection(
        None, None, {"class_name": target, "confidence": confidence}
    )


def add_upload_task(queue, tmp_path, with_file: bool = True):
    image_path = tmp_path / "12-00-00_cat.jpg"
    if with_file:
        image_path.write_bytes(b"jpeg")
    return queue.add_upload_task(
        image_path=image_path,
        target="cat",
        confidence=0.9,
        timestamp=datetime(2026, 9, 11, 12, 0, 0),
    )


def add_manual_task(queue, tmp_path, with_file: bool = True):
    """往队列里放一条手动保存的补传任务"""
    image_path = tmp_path / "12-00-00_manual.jpg"
    if with_file:
        image_path.write_bytes(b"jpeg")
    return queue.add_upload_task(
        image_path=image_path,
        target="manual",
        confidence=1.0,
        timestamp=datetime(2026, 9, 13, 12, 0, 0),
        task_type="manual",
    )


class TestRetryTask:
    def test_upload_task_removed_after_success(self, tmp_path):
        detector = make_detector(tmp_path)
        add_upload_task(detector.pending_queue, tmp_path)

        detector._process_pending_tasks()

        assert detector.pending_queue.get_pending_tasks() == []
        assert len(detector.uploader.calls) == 1
        assert len(detector.pusher.calls) == 1

    def test_upload_task_becomes_push_task_when_push_fails(self, tmp_path):
        detector = make_detector(tmp_path, pusher=FakePusher(success=False))
        add_upload_task(detector.pending_queue, tmp_path)

        detector._process_pending_tasks()

        remaining = detector.pending_queue.get_pending_tasks()
        assert len(remaining) == 1
        assert remaining[0]["type"] == "push"
        assert remaining[0]["image_key"] == detector.uploader.key

    def test_push_task_with_image_key_does_not_need_local_file(self, tmp_path):
        detector = make_detector(tmp_path)
        detector.pending_queue.add_push_task(
            image_path=tmp_path / "gone.jpg",
            target="cat",
            confidence=0.9,
            timestamp=datetime(2026, 9, 11, 12, 0, 0),
            image_key="detections/2026-09-11/12-00-00_cat.jpg",
        )

        detector._process_pending_tasks()

        assert detector.pending_queue.get_pending_tasks() == []
        assert len(detector.pusher.calls) == 1

    def test_upload_task_without_local_file_is_discarded(self, tmp_path):
        detector = make_detector(tmp_path)
        add_upload_task(detector.pending_queue, tmp_path, with_file=False)

        detector._process_pending_tasks()

        assert detector.pending_queue.get_pending_tasks() == []
        assert detector.uploader.calls == []

    def test_failed_push_keeps_task_and_counts_retry(self, tmp_path):
        detector = make_detector(tmp_path, pusher=FakePusher(success=False))
        task_file = detector.pending_queue.add_push_task(
            image_path=tmp_path / "a.jpg",
            target="cat",
            confidence=0.9,
            timestamp=datetime(2026, 9, 11, 12, 0, 0),
            image_key="detections/2026-09-11/12-00-00_cat.jpg",
        )

        detector._process_pending_tasks()

        assert detector.pending_queue.get_retry_count(task_file) == 1

    def test_task_over_max_retries_is_dropped(self, tmp_path):
        detector = make_detector(tmp_path, max_retries=2)
        task_file = detector.pending_queue.add_push_task(
            image_path=tmp_path / "a.jpg",
            target="cat",
            confidence=0.9,
            timestamp=datetime(2026, 9, 11, 12, 0, 0),
            image_key="detections/2026-09-11/12-00-00_cat.jpg",
        )
        detector.pending_queue.increment_retry(task_file)
        detector.pending_queue.increment_retry(task_file)

        detector._process_pending_tasks()

        assert detector.pending_queue.get_pending_tasks() == []
        assert detector.pusher.calls == []


class TestManualSave:
    """手动保存：存下当前画面并上传，失败进队列补传，但从不推送

    这条记录是用户在面板上看着画面按出来的，不是检测结果，所以既不画检测框
    （按下那一刻 YOLO 跑没跑过这一帧纯属巧合），也不推 Telegram（人就在面板
    前面，再推一条通知没有意义）。
    """

    def test_signal_handler_only_raises_the_flag(self, tmp_path):
        """信号处理器里不能碰存储和上传：它会在任意字节码位置打断主线程"""
        detector = make_detector(tmp_path)

        detector.request_manual_save()

        assert detector._manual_save_requested is True
        assert detector.storage.saved == []
        assert detector.uploader.calls == []

    def test_saves_current_frame_and_uploads_it(self, tmp_path):
        detector = make_detector(tmp_path)

        detector._save_manual_frame(None)

        assert detector.storage.saved == ["manual"]
        assert len(detector.uploader.calls) == 1
        assert detector.pusher.calls == []
        assert detector.pending_queue.get_pending_tasks() == []

    def test_failed_upload_is_queued_as_manual(self, tmp_path):
        detector = make_detector(tmp_path, uploader=FakeUploader(fail=True))

        detector._save_manual_frame(None)

        pending = detector.pending_queue.get_pending_tasks()
        assert [task["type"] for task in pending] == ["manual"]

    def test_queued_manual_task_is_uploaded_without_pushing(self, tmp_path):
        detector = make_detector(tmp_path)
        add_manual_task(detector.pending_queue, tmp_path)

        detector._process_pending_tasks()

        assert detector.pending_queue.get_pending_tasks() == []
        assert len(detector.uploader.calls) == 1
        assert detector.pusher.calls == []

    def test_queued_manual_task_stays_queued_when_upload_fails(self, tmp_path):
        detector = make_detector(tmp_path, uploader=FakeUploader(fail=True))
        task_file = add_manual_task(detector.pending_queue, tmp_path)

        detector._process_pending_tasks()

        assert len(detector.pending_queue.get_pending_tasks()) == 1
        assert detector.pending_queue.get_retry_count(task_file) == 1

    def test_queued_manual_task_survives_push_disabled(self, tmp_path):
        """推送开关管的是通知，不该把这条记录的补传一起丢掉"""
        detector = make_detector(tmp_path)
        detector.push_enabled = False
        add_manual_task(detector.pending_queue, tmp_path)

        detector._process_pending_tasks()

        assert detector.pending_queue.get_pending_tasks() == []
        assert len(detector.uploader.calls) == 1
        assert detector.pusher.calls == []


class TestRealtimeLocalWrite:
    """实时帧写本地中转目录（tmpfs）

    树莓派不再定时向 R2 传实时图：检测进程把最新帧写到本地，面板打开时由
    Web Worker 经隧道现拉。摘要和图像写在一起，拉取时两者描述同一帧。
    """

    FRAME = np.zeros((1232, 1640, 3), dtype=np.uint8)
    METADATA = {"ExposureTime": 30303, "AnalogueGain": 4.2}

    def due(self, detector, interval: int = 10):
        """把计时推到该写了"""
        detector.realtime_upload_interval = interval
        detector.last_realtime_upload = datetime.now() - timedelta(seconds=interval + 1)
        return detector

    def test_writes_image_and_summary_to_local_dir(self, tmp_path):
        detector = self.due(make_detector(tmp_path))

        detector._refresh_realtime_frame(self.FRAME, self.METADATA)

        image_path = detector.realtime_dir / "latest.jpg"
        meta_path = detector.realtime_dir / "latest.json"
        assert image_path.is_file()
        assert image_path.stat().st_size > 0
        summary = json.loads(meta_path.read_text(encoding="utf-8"))
        assert summary == {
            "width": 1640,
            "height": 1232,
            "exposure_us": 30303.0,
            "gain": 4.2,
        }

    def test_waits_for_the_interval(self, tmp_path):
        detector = make_detector(tmp_path)
        detector.realtime_upload_interval = 10
        detector.last_realtime_upload = datetime.now()

        detector._refresh_realtime_frame(self.FRAME, self.METADATA)

        assert not (detector.realtime_dir / "latest.jpg").exists()

    def test_first_frame_only_starts_the_clock(self, tmp_path):
        detector = make_detector(tmp_path)
        detector.realtime_upload_interval = 10
        detector.last_realtime_upload = None

        detector._refresh_realtime_frame(self.FRAME, self.METADATA)

        assert not (detector.realtime_dir / "latest.jpg").exists()

    def test_write_failure_does_not_raise(self, tmp_path):
        """本地目录写不进去（tmpfs 异常、磁盘满）只记日志，不能带崩主循环"""
        detector = self.due(make_detector(tmp_path))
        # realtime_dir 指向一个「路径上是普通文件」的位置，mkdir 必然失败
        blocker = tmp_path / "blocker"
        blocker.write_text("file, not dir")
        detector.realtime_dir = blocker / "realtime"

        detector._refresh_realtime_frame(self.FRAME, self.METADATA)  # 不抛异常


class TestPeriodicRetry:
    def test_retries_without_network_recovery(self, tmp_path):
        """网络一直在线、从未断线时也应定期重试（此前只能等断网恢复）"""
        monitor = FakeNetworkMonitor(online=True, recovery=False)
        detector = make_detector(tmp_path, monitor=monitor)
        detector.pending_queue.add_push_task(
            image_path=tmp_path / "a.jpg",
            target="cat",
            confidence=0.9,
            timestamp=datetime(2026, 9, 11, 12, 0, 0),
            image_key="detections/2026-09-11/12-00-00_cat.jpg",
        )
        detector._last_network_check = datetime.now()

        detector._check_network_and_retry()

        assert detector.pending_queue.get_pending_tasks() == []
        assert len(detector.pusher.calls) == 1

    def test_skips_retry_when_offline(self, tmp_path):
        monitor = FakeNetworkMonitor(online=False, recovery=False)
        detector = make_detector(tmp_path, monitor=monitor)
        detector.pending_queue.add_push_task(
            image_path=tmp_path / "a.jpg",
            target="cat",
            confidence=0.9,
            timestamp=datetime(2026, 9, 11, 12, 0, 0),
            image_key="detections/2026-09-11/12-00-00_cat.jpg",
        )
        detector._last_network_check = datetime.now()

        detector._check_network_and_retry()

        assert len(detector.pending_queue.get_pending_tasks()) == 1
        assert detector.pusher.calls == []

    def test_no_network_request_when_queue_empty(self, tmp_path):
        monitor = FakeNetworkMonitor(online=True)
        detector = make_detector(tmp_path, monitor=monitor)
        detector._last_network_check = datetime.now()

        detector._check_network_and_retry()

        assert monitor.online_calls == 0

    def test_corrupt_task_file_is_cleared_even_when_queue_looks_empty(self, tmp_path):
        """队列里只剩读不出来的坏文件时，也应当被清理掉

        以前会因为读不出任何任务而永远跳过清理，坏文件每轮被重复读取。
        """
        monitor = FakeNetworkMonitor(online=True)
        detector = make_detector(tmp_path, monitor=monitor)
        corrupt = (
            detector.pending_queue.pending_path / "upload_2026-05-09_14-15-16_cat.json"
        )
        corrupt.write_text("")
        detector._last_network_check = datetime.now()

        detector._check_network_and_retry()

        assert not corrupt.exists()

    def test_corrupt_task_file_does_not_block_valid_task(self, tmp_path):
        detector = make_detector(tmp_path)
        corrupt = (
            detector.pending_queue.pending_path / "upload_2026-05-09_14-15-16_cat.json"
        )
        corrupt.write_text("")
        detector.pending_queue.add_push_task(
            image_path=tmp_path / "a.jpg",
            target="cat",
            confidence=0.9,
            timestamp=datetime(2026, 9, 11, 12, 0, 0),
            image_key="detections/2026-09-11/12-00-00_cat.jpg",
        )
        detector._last_network_check = datetime.now()

        detector._check_network_and_retry()

        assert not corrupt.exists()
        assert detector.pending_queue.get_pending_tasks() == []
        assert len(detector.pusher.calls) == 1

    def test_recovery_triggers_retry(self, tmp_path):
        monitor = FakeNetworkMonitor(online=True, recovery=True)
        detector = make_detector(tmp_path, monitor=monitor)
        detector.pending_queue.add_push_task(
            image_path=tmp_path / "a.jpg",
            target="cat",
            confidence=0.9,
            timestamp=datetime(2026, 9, 11, 12, 0, 0),
            image_key="detections/2026-09-11/12-00-00_cat.jpg",
        )

        detector._check_network_and_retry()

        assert detector.pending_queue.get_pending_tasks() == []
        assert len(detector.pusher.calls) == 1


class TestPushDisabled:
    """推送关闭时：不发请求，也不往队列里写任务

    写进去的任务永远等不到成功，只会一直重试、一直占着队列。
    """

    def test_detection_is_still_uploaded_but_not_pushed(self, tmp_path):
        detector = make_detector(tmp_path)
        detector.push_enabled = False

        detect(detector)

        assert detector.storage.saved == ["cat"]
        assert len(detector.uploader.calls) == 1
        assert detector.pusher.calls == []
        assert detector.pending_queue.get_pending_tasks() == []

    def test_upload_task_is_still_retried(self, tmp_path):
        """上传任务不能因为推送关掉就丢掉：Web 界面还等着这张图"""
        detector = make_detector(tmp_path)
        detector.push_enabled = False
        add_upload_task(detector.pending_queue, tmp_path)

        detector._process_pending_tasks()

        assert len(detector.uploader.calls) == 1
        assert detector.pusher.calls == []
        assert detector.pending_queue.get_pending_tasks() == []

    def test_queued_push_task_is_discarded(self, tmp_path):
        """关闭推送后，队列里等着的通知已经没有意义，不该再重试"""
        detector = make_detector(tmp_path)
        detector.push_enabled = False
        detector.pending_queue.add_push_task(
            image_path=tmp_path / "a.jpg",
            target="cat",
            confidence=0.9,
            timestamp=datetime(2026, 9, 11, 12, 0, 0),
            image_key="detections/2026-09-11/12-00-00_cat.jpg",
        )

        detector._process_pending_tasks()

        assert detector.pusher.calls == []
        assert detector.pending_queue.get_pending_tasks() == []

    def test_queued_push_task_is_still_sent_when_enabled(self, tmp_path):
        """开关打开时照常处理，防止上面的丢弃逻辑误伤"""
        detector = make_detector(tmp_path)
        detector.pending_queue.add_push_task(
            image_path=tmp_path / "a.jpg",
            target="cat",
            confidence=0.9,
            timestamp=datetime(2026, 9, 11, 12, 0, 0),
            image_key="detections/2026-09-11/12-00-00_cat.jpg",
        )

        detector._process_pending_tasks()

        assert len(detector.pusher.calls) == 1


class TestCooldown:
    """冷却按「处理过一次」推进，而不是按「推送成功」推进

    按推送成功推进时，推送一旦是坏的或关着的，冷却就完全不生效：有持续运动时
    每个推理间隔都会重新存图、重新上传。
    """

    def test_repeated_detection_is_throttled_when_push_fails(self, tmp_path):
        detector = make_detector(tmp_path, pusher=FakePusher(success=False))

        detect(detector)
        detect(detector)

        assert detector.storage.saved == ["cat"]
        assert len(detector.uploader.calls) == 1
        assert len(detector.pusher.calls) == 1
        assert len(detector.pending_queue.get_pending_tasks()) == 1

    def test_repeated_detection_is_throttled_when_push_disabled(self, tmp_path):
        detector = make_detector(tmp_path)
        detector.push_enabled = False

        detect(detector)
        detect(detector)

        assert detector.storage.saved == ["cat"]
        assert len(detector.uploader.calls) == 1

    def test_cooldown_expires(self, tmp_path):
        detector = make_detector(tmp_path)
        detector.last_handled_time["cat"] = datetime.now() - timedelta(
            seconds=detector.cooldown_seconds + 1
        )

        detect(detector)

        assert detector.storage.saved == ["cat"]

    def test_other_target_is_not_throttled(self, tmp_path):
        detector = make_detector(tmp_path)

        detect(detector, target="cat")
        detect(detector, target="person")

        assert detector.storage.saved == ["cat", "person"]


class TestIsDue:
    def test_first_run_is_due(self):
        assert CatDetector._is_due(None, 60, datetime.now())

    def test_not_due_before_interval(self):
        now = datetime(2026, 9, 11, 12, 0, 0)

        assert not CatDetector._is_due(now, 60, now.replace(second=30))

    def test_due_after_interval(self):
        now = datetime(2026, 9, 11, 12, 0, 0)

        assert CatDetector._is_due(now, 60, now.replace(minute=1))


class StubCleaner:
    """可观测的清理器替身"""

    def __init__(self, on_cleanup=None):
        self.calls = 0
        self.on_cleanup = on_cleanup

    def cleanup(self) -> int:
        self.calls += 1
        if self.on_cleanup:
            self.on_cleanup()
        return 0

    def seconds_until_next_run(self) -> float:
        return 0.01


def _wait_for(predicate, timeout: float = 2.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class TestCleanerThread:
    def test_cleanup_runs_repeatedly(self, tmp_path):
        """清理线程不只是启动时清理一次，而应持续按周期执行"""
        detector = make_detector(tmp_path)
        cleaner = StubCleaner()
        detector.cleaner = cleaner
        detector._cleaner_stop = threading.Event()

        detector._start_cleaner_thread()
        repeated = _wait_for(lambda: cleaner.calls >= 3)
        detector._cleaner_stop.set()

        assert repeated

    def test_cleanup_error_does_not_kill_thread(self, tmp_path):
        detector = make_detector(tmp_path)
        states = {"first": True}

        def boom():
            if states["first"]:
                states["first"] = False
                raise OSError("disk on fire")

        cleaner = StubCleaner(on_cleanup=boom)
        detector.cleaner = cleaner
        detector._cleaner_stop = threading.Event()

        detector._start_cleaner_thread()
        recovered = _wait_for(lambda: cleaner.calls >= 3)
        detector._cleaner_stop.set()

        assert recovered

    def test_stop_event_ends_loop(self, tmp_path):
        detector = make_detector(tmp_path)
        cleaner = StubCleaner()
        detector.cleaner = cleaner
        detector._cleaner_stop = threading.Event()

        detector._start_cleaner_thread()
        assert _wait_for(lambda: cleaner.calls >= 1)
        detector._cleaner_stop.set()

        # 停止事件置位后不应再有新的清理调用
        calls_after_stop = cleaner.calls
        time.sleep(0.1)
        assert cleaner.calls == calls_after_stop
