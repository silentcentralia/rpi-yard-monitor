"""检测类别（targets）的生效路径测试

面板上的「猫 / 人」开关最终落到 config.yaml 的 detection.targets。这条链路有两段
容易断：YOLO 检测器要按 targets 过滤，以及 SIGHUP 热重载要把新的 targets 推给
运行中的检测器。第二段断了的话，面板开关按下去只改了文件，正在跑的进程毫无反应。
"""

import yaml

from src.detector.yolo import YOLODetector
from src.main import CatDetector
from src.utils.logger import get_logger


class FakeBox:
    """ultralytics 的 box：cls / conf / xyxy 都是取下标 0 的张量"""

    def __init__(self, cls_id: int, confidence: float):
        self.cls = [cls_id]
        self.conf = [confidence]
        self.xyxy = [[10, 10, 50, 50]]


class FakeResult:
    def __init__(self, boxes):
        self.boxes = boxes


class FakeModel:
    """返回固定检测结果，替掉真正的 ultralytics 模型

    调用参数记在 calls 里：模型调用以前不带 conf，被 ultralytics 的默认 conf=0.25
    截断过，留个可断言的口子
    """

    def __init__(self, boxes):
        self.boxes = boxes
        self.calls: list[dict] = []

    def __call__(self, frame, **kwargs):
        self.calls.append(kwargs)
        return [FakeResult(self.boxes)]


CAT_CLASS = 15
PERSON_CLASS = 0


def make_yolo(targets: list[str], boxes) -> YOLODetector:
    """跳过模型加载，只留 targets 过滤这段要测的逻辑"""
    detector = object.__new__(YOLODetector)
    detector.logger = get_logger("yolo_targets_test")
    detector.targets = targets
    detector.thresholds = {"cat": 0.5, "person": 0.5}
    detector.imgsz = 960
    detector.conf_floor = 0.05
    detector.model = FakeModel(boxes)
    return detector


class FakeYolo:
    def __init__(self):
        self.thresholds = None
        self.targets = None

    def update_thresholds(self, thresholds):
        self.thresholds = thresholds

    def update_targets(self, targets):
        self.targets = targets


class FakeMotion:
    def __init__(self):
        self.threshold = None
        self.process_width = None

    def update_threshold(self, threshold):
        self.threshold = threshold

    def update_process_width(self, process_width):
        self.process_width = process_width


def make_cat_detector(tmp_path, config_text: str) -> CatDetector:
    """只带热重载所需依赖的 CatDetector（跳过摄像头/模型初始化）"""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(config_text, encoding="utf-8")

    detector = object.__new__(CatDetector)
    detector.logger = get_logger("cat_detector_reload_test")
    detector.config_path = str(config_path)
    detector.yolo_detector = FakeYolo()
    detector.motion_detector = FakeMotion()
    return detector


class TestTargetFiltering:
    def test_ignores_classes_outside_targets(self):
        detector = make_yolo(
            targets=["person"],
            boxes=[FakeBox(CAT_CLASS, 0.9), FakeBox(PERSON_CLASS, 0.9)],
        )

        detections = detector.detect(None)

        assert [d["class_name"] for d in detections] == ["person"]

    def test_update_targets_changes_what_gets_detected(self):
        """关掉猫之后，画面里的猫不该再被报出来"""
        detector = make_yolo(
            targets=["person"],
            boxes=[FakeBox(CAT_CLASS, 0.9), FakeBox(PERSON_CLASS, 0.9)],
        )

        detector.update_targets(["cat"])

        detections = detector.detect(None)
        assert [d["class_name"] for d in detections] == ["cat"]


class TestConfidenceFloor:
    def test_box_below_the_legacy_default_is_returned(self):
        """配置阈值低于 0.25 时必须真的生效

        模型调用以前不带 conf，ultralytics 默认 conf=0.25 会把 0.12 的框提前丢掉，
        面板上写 10% 也一样漏——正是这次要修的漏报根因。
        """
        detector = make_yolo(targets=["cat"], boxes=[FakeBox(CAT_CLASS, 0.12)])
        detector.thresholds = {"cat": 0.1}

        detections = detector.detect(None)

        assert [d["class_name"] for d in detections] == ["cat"]
        assert detector.model.calls[-1]["conf"] == 0.05
        assert detector.model.calls[-1]["imgsz"] == 960

    def test_threshold_still_applies_above_the_floor(self):
        """conf_floor 只决定模型出多少框，最终判定仍是各类阈值"""
        detector = make_yolo(
            targets=["cat"],
            boxes=[FakeBox(CAT_CLASS, 0.12), FakeBox(CAT_CLASS, 0.9)],
        )
        detector.thresholds = {"cat": 0.2}

        detections = detector.detect(None)

        assert [d["confidence"] for d in detections] == [0.9]


class TestReloadConfig:
    def test_applies_detection_targets(self, tmp_path, full_config):
        detector = make_cat_detector(
            tmp_path, full_config(detection={"targets": ["person"]})
        )

        detector.reload_config()

        assert detector.yolo_detector.targets == ["person"]

    def test_incomplete_config_keeps_the_running_one(self, tmp_path, full_config):
        """配置缺项时整份新配置都不生效，正在跑的进程照旧

        缺项以前会静默退回代码里的默认值，那正是「文件里写着一个值、进程按另一个
        值跑」的来源。改成整份校验、整份替换之后，读到一半才失败留下半新半旧配置
        的情况也不存在了。
        """
        detector = make_cat_detector(
            tmp_path,
            full_config(detection={"targets": ["person"], "cooldown_seconds": 60}),
        )
        detector.reload_config()
        assert detector.cooldown_seconds == 60

        # 手改坏的文件：抽掉 targets
        broken = yaml.safe_load(full_config(detection={"cooldown_seconds": 300}))
        del broken["detection"]["targets"]
        (tmp_path / "config.yaml").write_text(
            yaml.safe_dump(broken, allow_unicode=True), encoding="utf-8"
        )

        detector.reload_config()

        assert detector.yolo_detector.targets == ["person"]
        assert detector.cooldown_seconds == 60
