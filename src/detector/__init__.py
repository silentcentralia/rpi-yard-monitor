"""检测模块"""

from .motion import MotionDetector
from .yolo import YOLODetector

__all__ = ["MotionDetector", "YOLODetector"]