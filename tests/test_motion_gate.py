"""推理闸门的运动保持窗口测试

闸门按「最近有没有运动」而不是「这一帧有没有运动」放行：猫在两次闸门之间走过、
或在闸门打开那帧刚好静止，按当帧判定就永远轮不到推理。
"""

from datetime import datetime, timedelta
from typing import Optional

from src.main import CatDetector
from src.utils.logger import get_logger


def make_detector(hold_seconds: float, last_motion: Optional[datetime]) -> CatDetector:
    """只带闸门所需状态的 CatDetector（跳过摄像头/模型初始化）"""
    detector = object.__new__(CatDetector)
    detector.logger = get_logger("motion_gate_test")
    detector.motion_hold_seconds = hold_seconds
    detector._last_motion_at = last_motion
    return detector


class TestMotionRecent:
    def test_no_motion_yet_blocks_inference(self):
        detector = make_detector(10.0, None)

        assert not detector._motion_recent()

    def test_motion_inside_window_allows_inference(self):
        detector = make_detector(10.0, datetime.now() - timedelta(seconds=3))

        assert detector._motion_recent()

    def test_motion_outside_window_blocks_inference(self):
        detector = make_detector(10.0, datetime.now() - timedelta(seconds=30))

        assert not detector._motion_recent()
