"""pytest 全局配置

树莓派专有的依赖（picamera2 / ultralytics）在开发机上不可用，
这里用占位模块替代，使不依赖硬件的逻辑可以正常导入和测试。
"""

import copy
import sys
import types

import pytest
import yaml


def _stub_module(name: str, **attributes) -> None:
    """若模块不可用则注册一个占位模块

    只用于让不依赖硬件的模块能被导入；真正使用这些模块的测试仍需要真实环境。
    """
    try:
        __import__(name)
    except Exception:
        module = types.ModuleType(name)
        for key, value in attributes.items():
            setattr(module, key, value)
        sys.modules[name] = module


class _FakePicamera2:
    """Picamera2 占位实现（仅用于导入）"""


class _FakeYOLO:
    """YOLO 占位实现（仅用于导入）"""


_stub_module("picamera2", Picamera2=_FakePicamera2)
_stub_module("ultralytics", YOLO=_FakeYOLO)


# 一份能通过 load_config 校验的完整配置。配置项不再有代码兜底，缺项会被拒绝，
# 所以测试用的配置也得写全，各测试只覆盖自己关心的那几项。取值与
# config/config.example.yaml 一致，面板相关的几个（50%、2、30、10、5）还被
# test_control_server 断言着。
BASE_CONFIG: dict = {
    "camera": {
        "device": 0,
        "fps": 1,
        "resolution": [1640, 1232],
        "tuning": None,
    },
    "control": {
        "worker_url": "https://worker.example.com",
        "poll_interval": 1800,
    },
    "detection": {
        "model_path": "models/yolov8n.pt",
        "imgsz": 960,
        "conf_floor": 0.05,
        "motion_threshold": 0.002,
        "motion_process_width": 640,
        "motion_hold_seconds": 10.0,
        "cooldown_seconds": 30,
        "inference_interval": 5.0,
        "targets": ["cat", "person"],
        "thresholds": {"cat": 0.5, "person": 0.5},
    },
    "logging": {"level": "INFO", "file": None},
    "network": {
        "check_url": "https://cloudflare.com/cdn-cgi/trace",
        "check_interval": 300,
        "retry_interval": 30,
        "max_retries": 30,
    },
    "push": {"worker_url": "https://worker.example.com", "enabled": True},
    "r2": {
        "bucket_name": "monitor",
        "endpoint_url": "https://example.r2.cloudflarestorage.com",
        "realtime_upload_interval": 10,
    },
    "storage": {"local_path": "/data", "local_retention_days": 7},
    "web": {"refresh_interval": 5},
}


@pytest.fixture
def full_config():
    """返回一个「生成完整配置文本」的函数，可按段覆盖

    用法：``full_config()`` 或 ``full_config(detection={"targets": ["person"]})``。
    """

    def _build(**sections) -> str:
        config = copy.deepcopy(BASE_CONFIG)
        for name, values in sections.items():
            config[name].update(values)
        return yaml.safe_dump(config, allow_unicode=True, sort_keys=False)

    return _build
