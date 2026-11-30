"""YOLO 目标检测模块"""

import cv2
import numpy as np
from datetime import datetime
from pathlib import Path
from ultralytics import YOLO

from ..utils.logger import get_logger

# NMS 的 IoU 阈值与单帧最大检出数。ultralytics 的默认值就是这两个，显式传是为了
# 让推理参数全在代码里看得见：库默认值改了以后，行为变化不该是隐形的
IOU_THRESHOLD = 0.7
MAX_DET = 50


class YOLODetector:
    """YOLO 目标检测器"""

    # COCO 数据集类别映射
    TARGET_CLASSES = {
        15: "cat",
        0: "person",
    }

    def __init__(
        self,
        model_path: str = "models/yolov8n.pt",
        thresholds: dict[str, float] = {"cat": 0.5, "person": 0.5},
        targets: list[str] = ["cat", "person"],
        imgsz: int = 960,
        conf_floor: float = 0.05,
    ):
        """
        Args:
            model_path: YOLO 模型路径
            thresholds: 各类置信度阈值 {"cat": 0.5, "person": 0.5}
            targets: 要检测的目标类别列表
            imgsz: 模型输入边长。相机 1640x1232 会被缩放/letterbox 到这个尺寸，
                远处的猫能剩下多少像素由它决定，比模型本身更影响召回
            conf_floor: 模型内部的置信度下限。必须低于 thresholds 里的每个值：
                ultralytics predict 默认 conf=0.25，配置里低于 0.25 的阈值会被
                这个默认值静默截断，等于没生效

        Raises:
            FileNotFoundError: 如果模型文件不存在
            RuntimeError: 如果模型加载失败
        """
        self.logger = get_logger()
        self.model_path = model_path
        self.thresholds = thresholds
        self.targets = targets
        self.imgsz = imgsz
        self.conf_floor = conf_floor

        # 检查模型文件是否存在
        model_file = Path(model_path)
        if not model_file.exists():
            raise FileNotFoundError(
                f"YOLO 模型文件不存在: {model_path}\n"
                "请下载模型文件: https://github.com/ultralytics/assets/releases/download/v8.1.0/yolov8n.pt"
            )

        # 加载模型
        try:
            self.logger.info(f"Loading YOLO model from {model_path}")
            self.model = YOLO(model_path)
            self.logger.info("YOLO model loaded successfully")
        except Exception as e:
            raise RuntimeError(f"Failed to load YOLO model: {e}")

    def detect(
        self,
        frame: np.ndarray,
    ) -> list[dict]:
        """检测帧中的目标

        模型以 conf_floor 出框（不是 ultralytics 默认的 0.25），最终判定用
        self.thresholds，所以配置里低于 0.25 的阈值现在真的会生效。

        Args:
            frame: 输入帧（BGR 格式）

        Returns:
            检测结果列表，每个元素包含：
            - class_name: 类别名称
            - confidence: 置信度
            - bbox: 边界框 [x1, y1, x2, y2]
        """
        results = self.model(
            frame,
            imgsz=self.imgsz,
            conf=self.conf_floor,
            iou=IOU_THRESHOLD,
            max_det=MAX_DET,
            verbose=False,
        )

        detections = []
        for result in results:
            boxes = result.boxes
            if boxes is None:
                continue

            for box in boxes:
                cls_id = int(box.cls[0])
                confidence = float(box.conf[0])

                # 检查是否为目标类别
                class_name = self.TARGET_CLASSES.get(cls_id)
                if class_name is None or class_name not in self.targets:
                    continue

                # 检查置信度（使用各类阈值）
                threshold = self.thresholds.get(class_name, 0.5)
                if confidence < threshold:
                    continue

                # 获取边界框
                x1, y1, x2, y2 = map(int, box.xyxy[0])

                detections.append({
                    "class_name": class_name,
                    "confidence": confidence,
                    "bbox": [x1, y1, x2, y2],
                })

        return detections

    def draw_detections(
        self,
        frame: np.ndarray,
        detections: list[dict],
    ) -> np.ndarray:
        """在帧上绘制检测结果

        Args:
            frame: 输入帧
            detections: 检测结果列表

        Returns:
            绘制后的帧
        """
        result_frame = frame.copy()

        for det in detections:
            x1, y1, x2, y2 = det["bbox"]
            class_name = det["class_name"]
            confidence = det["confidence"]

            # 选择颜色
            color = (0, 255, 0) if class_name == "cat" else (255, 0, 0)

            # 绘制边界框
            cv2.rectangle(result_frame, (x1, y1), (x2, y2), color, 2)

            # 绘制标签
            label = f"{class_name}: {confidence:.0%}"
            cv2.putText(
                result_frame,
                label,
                (x1, y1 - 10),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                color,
                2,
            )

        # 添加时间戳
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cv2.putText(
            result_frame,
            timestamp,
            (10, 30),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            (0, 0, 255),
            2,
        )

        return result_frame

    def update_thresholds(self, thresholds: dict[str, float]) -> None:
        """更新置信度阈值

        Args:
            thresholds: 各类置信度阈值 {"cat": 0.5, "person": 0.5}
        """
        self.thresholds = thresholds
        self.logger.info(f"Updated detection thresholds: {thresholds}")

    def update_targets(self, targets: list[str]) -> None:
        """更新要检测的目标类别

        面板上的「猫 / 人」开关改的就是这个列表，空列表表示两类都不报。

        Args:
            targets: 要检测的目标类别列表
        """
        self.targets = targets
        self.logger.info(f"Updated detection targets: {targets}")
