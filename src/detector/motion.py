"""运动检测模块"""

from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

# 二值化用的灰度差阈值：低于它的像素变化算噪声
PIXEL_DELTA_THRESHOLD = 25

# 判定运动前先做一次开运算，把传感器噪声、单像素雨点这类散点去掉。阈值调到
# 0.002 这个量级之后，没有这一步画面噪点就足以一直触发推理
MORPH_KERNEL = np.ones((3, 3), np.uint8)


@dataclass(frozen=True)
class MotionResult:
    """一次运动分析的结果

    Attributes:
        detected: 最大连通域是否达到运动阈值
        blob_bbox: 最大运动连通域的外接框（全帧坐标 (x1, y1, x2, y2)），
            没有连通域时为 None
        blob_ratio: 最大连通域面积 / 处理帧像素数
        change_ratio: 变化像素比例（不区分连通域，留作日志与诊断）
    """

    detected: bool
    blob_bbox: Optional[tuple[int, int, int, int]]
    blob_ratio: float
    change_ratio: float


class MotionDetector:
    """基于帧差异的运动检测器"""

    def __init__(
        self,
        threshold: float = 0.002,
        blur_size: int = 21,
        process_width: int = 640,
    ):
        """
        Args:
            threshold: 最大运动连通域面积占处理帧面积的比例。按最大连通域而不是
                变化像素总数来判：远处的猫整只也只占很小一块，用总面积口径会被
                风吹草动和噪点淹没，只能把阈值抬到漏报的水平
            blur_size: 模糊核大小
            process_width: 比较前将图像缩放到该宽度。它同时决定远处小目标还剩
                多少对比度——320 宽时一只远处的猫会被 INTER_AREA 平均掉
        """
        self.threshold = threshold
        self.blur_size = blur_size
        self.process_width = process_width
        self.prev_frame: Optional[np.ndarray] = None

    def analyze(self, frame: np.ndarray) -> MotionResult:
        """分析当前帧的运动

        Args:
            frame: 当前帧（BGR 格式）

        Returns:
            MotionResult（首帧没有可比对象，固定返回未检出）
        """
        # 转灰度 -> 缩小 -> 模糊（缩小放在模糊前，进一步省算力）
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        gray, frame_scale = self._downscale(gray)
        gray = cv2.GaussianBlur(gray, (self.blur_size, self.blur_size), 0)

        if self.prev_frame is None:
            self.prev_frame = gray
            return MotionResult(False, None, 0.0, 0.0)

        # 计算帧差异
        frame_delta = cv2.absdiff(self.prev_frame, gray)
        thresh = cv2.threshold(
            frame_delta, PIXEL_DELTA_THRESHOLD, 255, cv2.THRESH_BINARY
        )[1]
        thresh = cv2.morphologyEx(thresh, cv2.MORPH_OPEN, MORPH_KERNEL)

        # 更新前一帧
        self.prev_frame = gray

        blob_bbox, blob_ratio = self._largest_blob(thresh, frame.shape, frame_scale)

        return MotionResult(
            detected=blob_ratio > self.threshold,
            blob_bbox=blob_bbox,
            blob_ratio=blob_ratio,
            change_ratio=float(np.count_nonzero(thresh)) / thresh.size,
        )

    def _largest_blob(
        self,
        thresh: np.ndarray,
        frame_shape: tuple[int, ...],
        frame_scale: float,
    ) -> tuple[Optional[tuple[int, int, int, int]], float]:
        """取最大的运动连通域

        Args:
            thresh: 二值化后的帧差（处理尺度）
            frame_shape: 原帧形状，用于把外接框裁进画面
            frame_scale: 处理帧 -> 原帧的坐标换算比

        Returns:
            (全帧坐标外接框, 面积占处理帧的比例)；没有连通域时为 (None, 0.0)
        """
        count, _, stats, _ = cv2.connectedComponentsWithStats(thresh, connectivity=8)
        if count <= 1:
            return None, 0.0

        index = int(stats[1:, cv2.CC_STAT_AREA].argmax()) + 1
        area = int(stats[index, cv2.CC_STAT_AREA])
        left = int(stats[index, cv2.CC_STAT_LEFT])
        top = int(stats[index, cv2.CC_STAT_TOP])
        right = left + int(stats[index, cv2.CC_STAT_WIDTH])
        bottom = top + int(stats[index, cv2.CC_STAT_HEIGHT])

        height, width = frame_shape[:2]
        x1 = max(0, min(int(left * frame_scale), width - 1))
        y1 = max(0, min(int(top * frame_scale), height - 1))
        x2 = max(x1 + 1, min(int(right * frame_scale), width))
        y2 = max(y1 + 1, min(int(bottom * frame_scale), height))

        return (x1, y1, x2, y2), area / thresh.size

    def _downscale(self, gray: np.ndarray) -> tuple[np.ndarray, float]:
        """将灰度图缩放到目标宽度

        Returns:
            (缩放后的灰度图, 处理帧 -> 原帧的坐标换算比)
        """
        height, width = gray.shape[:2]
        if width <= self.process_width:
            return gray, 1.0

        scale = self.process_width / width
        size = (self.process_width, max(1, int(height * scale)))
        resized = cv2.resize(gray, size, interpolation=cv2.INTER_AREA)
        return resized, 1.0 / scale

    def reset(self) -> None:
        """重置检测器状态"""
        self.prev_frame = None

    def update_threshold(self, threshold: float) -> None:
        """更新运动检测阈值

        Args:
            threshold: 新的连通域面积比例阈值
        """
        self.threshold = threshold

    def update_process_width(self, process_width: int) -> None:
        """更新比较前缩放到的宽度

        Args:
            process_width: 新的处理宽度（像素）
        """
        self.process_width = process_width
