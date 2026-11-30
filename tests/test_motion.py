"""运动检测测试

判定口径是**最大运动连通域的面积占比**：远处的猫整只也只占很小一块，用「变化像素
总数」口径会被风吹草动和噪点淹没，只能把阈值抬到漏报的水平。
"""

import numpy as np

from src.detector.motion import MotionDetector


def _blank(height: int = 720, width: int = 1280) -> np.ndarray:
    return np.zeros((height, width, 3), dtype=np.uint8)


def _iou(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> float:
    """两个 (x1, y1, x2, y2) 框的交并比"""
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    if x2 <= x1 or y2 <= y1:
        return 0.0

    intersection = (x2 - x1) * (y2 - y1)
    area_a = (a[2] - a[0]) * (a[3] - a[1])
    area_b = (b[2] - b[0]) * (b[3] - b[1])
    return intersection / (area_a + area_b - intersection)


class TestAnalyze:
    def test_first_frame_reports_no_motion(self):
        detector = MotionDetector()

        assert not detector.analyze(_blank()).detected

    def test_identical_frames_report_no_motion(self):
        detector = MotionDetector()
        frame = _blank()
        detector.analyze(frame)

        assert not detector.analyze(frame.copy()).detected

    def test_large_change_is_detected(self):
        detector = MotionDetector()
        detector.analyze(_blank())

        changed = _blank()
        changed[100:600, 100:1000] = 255

        assert detector.analyze(changed).detected

    def test_blob_bbox_covers_the_changed_region(self):
        detector = MotionDetector()
        detector.analyze(_blank())

        changed = _blank()
        changed[300:400, 600:700] = 255

        result = detector.analyze(changed)

        assert result.blob_bbox is not None
        assert _iou(result.blob_bbox, (600, 300, 700, 400)) >= 0.3

    def test_scattered_noise_is_not_motion(self):
        """单像素噪点不是运动：阈值降下来之后，靠形态学开运算挡住散点"""
        rng = np.random.default_rng(0)
        detector = MotionDetector(threshold=0.002)
        detector.analyze(_blank())

        noisy = _blank()
        coords = rng.integers(0, [720, 1280], size=(2000, 2))
        noisy[coords[:, 0], coords[:, 1]] = 255

        assert not detector.analyze(noisy).detected


class TestGateSensitivity:
    """同一帧在旧/新闸门参数下的差异

    1280x720 画面里 100x100（约占画面宽度 8%）的目标：这就是院子远处的猫那种量级。
    """

    @staticmethod
    def _frame_with_small_target() -> np.ndarray:
        changed = _blank()
        changed[300:400, 600:700] = 255
        return changed

    def test_small_target_is_detected_with_the_new_gate(self):
        detector = MotionDetector(threshold=0.002, process_width=640)
        detector.analyze(_blank())

        assert detector.analyze(self._frame_with_small_target()).detected

    def test_small_target_is_missed_by_the_old_gate(self):
        """旧参数（320 宽 + 0.02 变化像素比例）对同一帧不触发，所以那时根本不推理"""
        detector = MotionDetector(threshold=0.02, process_width=320)
        detector.analyze(_blank())

        assert not detector.analyze(self._frame_with_small_target()).detected


class TestDownscale:
    def test_frame_is_downscaled_before_comparison(self):
        detector = MotionDetector(process_width=320)
        detector.analyze(_blank())

        assert detector.prev_frame.shape == (180, 320)

    def test_small_frame_keeps_original_size(self):
        detector = MotionDetector(process_width=1920)
        detector.analyze(_blank(height=480, width=640))

        assert detector.prev_frame.shape == (480, 640)


class TestState:
    def test_update_threshold(self):
        detector = MotionDetector(threshold=0.02)
        detector.update_threshold(0.5)

        assert detector.threshold == 0.5

    def test_update_process_width(self):
        detector = MotionDetector(process_width=320)
        detector.update_process_width(640)

        assert detector.process_width == 640

    def test_reset_clears_previous_frame(self):
        detector = MotionDetector()
        detector.analyze(_blank())

        detector.reset()

        assert detector.prev_frame is None
