"""启动时的环境变量校验测试

推送关掉之后，PUSH_API_KEY 没配就是个无关紧要的事实。此前每次启动都会因此刷
一条「环境变量配置问题」，把真正的问题埋在噪声里。
"""

from src.main import CatDetector


class RecordingLogger:
    """只记录 warning 的替身"""

    def __init__(self):
        self.warnings = []

    def warning(self, message: str) -> None:
        self.warnings.append(message)


def make_detector(
    push_enabled: bool,
    monkeypatch,
    push_key: str = "your_push_api_key_here",
):
    detector = object.__new__(CatDetector)
    detector.config = {"push": {"enabled": push_enabled}}
    detector.logger = RecordingLogger()

    monkeypatch.setenv("R2_ACCESS_KEY", "real_access_key")
    monkeypatch.setenv("R2_SECRET_KEY", "real_secret_key")
    monkeypatch.setenv("PUSH_API_KEY", push_key)
    return detector


class TestPushKeyCheck:
    def test_warns_about_placeholder_push_key_when_push_enabled(self, monkeypatch):
        detector = make_detector(push_enabled=True, monkeypatch=monkeypatch)

        detector._validate_environment()

        assert any("PUSH_API_KEY" in w for w in detector.logger.warnings)

    def test_stays_quiet_about_push_key_when_push_disabled(self, monkeypatch):
        detector = make_detector(push_enabled=False, monkeypatch=monkeypatch)

        detector._validate_environment()

        assert detector.logger.warnings == []

    def test_stays_quiet_when_push_key_is_real(self, monkeypatch):
        detector = make_detector(
            push_enabled=True, monkeypatch=monkeypatch, push_key="real_key"
        )

        detector._validate_environment()

        assert detector.logger.warnings == []


class TestR2KeyCheck:
    def test_warns_about_placeholder_r2_key(self, monkeypatch):
        detector = make_detector(push_enabled=True, monkeypatch=monkeypatch)
        monkeypatch.setenv("R2_ACCESS_KEY", "your_r2_access_key_here")

        detector._validate_environment()

        assert any("R2_ACCESS_KEY" in w for w in detector.logger.warnings)

    def test_r2_is_still_checked_when_push_disabled(self, monkeypatch):
        """推送开关只管推送，不能顺手把 R2 的检查也一起关掉"""
        detector = make_detector(push_enabled=False, monkeypatch=monkeypatch)
        monkeypatch.setenv("R2_ACCESS_KEY", "your_r2_access_key_here")

        detector._validate_environment()

        assert any("R2_ACCESS_KEY" in w for w in detector.logger.warnings)
