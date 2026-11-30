"""控制服务 HTTP 接口测试

直接在本地端口启动 ThreadingHTTPServer，验证鉴权、配置读写、实时帧按需提供
和参数校验。
"""

import os
import signal
import threading
import time
from http.server import ThreadingHTTPServer

import pytest
import requests
import yaml

from src.control import server as control_server
from src.control.server import MAX_REQUEST_BODY, ControlHandler

API_KEY = "test-api-key"
AUTH = {"Authorization": f"Bearer {API_KEY}"}


@pytest.fixture
def server(tmp_path, full_config):
    """启动控制服务，返回 (base_url, config_path)"""
    config_path = tmp_path / "config.yaml"
    config_path.write_text(full_config(), encoding="utf-8")

    ControlHandler.API_KEY = API_KEY
    ControlHandler.CONFIG_PATH = str(config_path)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), ControlHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}", config_path
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def stub_detector_pid(monkeypatch, stdout: str) -> None:
    """把查询检测进程 PID 的 systemctl 调用换成固定输出"""

    class Result:
        def __init__(self, output: str):
            self.stdout = output

    monkeypatch.setattr(
        control_server.subprocess, "run", lambda *args, **kwargs: Result(stdout)
    )


def record_signals(monkeypatch) -> list[tuple[int, int]]:
    """记下控制服务发出的信号，不真的发出去"""
    signals: list[tuple[int, int]] = []
    monkeypatch.setattr(
        control_server.os, "kill", lambda pid, sig: signals.append((pid, sig))
    )
    return signals


class TestAuth:
    def test_missing_token_is_rejected(self, server):
        base, _ = server

        response = requests.get(f"{base}/api/config", timeout=5)

        assert response.status_code == 401

    def test_wrong_token_is_rejected(self, server):
        base, _ = server

        response = requests.get(
            f"{base}/api/config",
            headers={"Authorization": "Bearer wrong-token"},
            timeout=5,
        )

        assert response.status_code == 401

    def test_non_bearer_header_is_rejected(self, server):
        base, _ = server

        response = requests.get(
            f"{base}/api/config",
            headers={"Authorization": API_KEY},
            timeout=5,
        )

        assert response.status_code == 401

    def test_health_requires_auth_but_works(self, server):
        base, _ = server

        response = requests.get(f"{base}/health", headers=AUTH, timeout=5)

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


class TestGetConfig:
    def test_returns_ui_friendly_values(self, server):
        base, _ = server

        body = requests.get(f"{base}/api/config", headers=AUTH, timeout=5).json()

        assert body["cat_confidence"] == 50
        assert body["person_confidence"] == 50
        assert body["motion_threshold"] == 2
        assert body["cooldown_seconds"] == 30
        assert body["upload_interval"] == 10
        assert body["web_refresh_interval"] == 5

    def test_missing_config_file_returns_error(self, server):
        base, config_path = server
        config_path.unlink()

        response = requests.get(f"{base}/api/config", headers=AUTH, timeout=5)

        assert response.status_code == 500


def write_targets(config_path, targets: list[str]) -> None:
    """把 detection.targets 写进测试配置，模拟树莓派上已有的设置"""
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    data["detection"]["targets"] = targets
    config_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )


class TestDetectTargets:
    """检测类别开关

    面板上的「猫 / 人」开关就是 detection.targets 这份列表，读和写各转一道。
    """

    def test_both_targets_read_as_enabled(self, server):
        base, _ = server

        body = requests.get(f"{base}/api/config", headers=AUTH, timeout=5).json()

        assert body["cat_enabled"] is True
        assert body["person_enabled"] is True

    def test_reads_targets_from_config(self, server):
        base, config_path = server
        write_targets(config_path, ["person"])

        body = requests.get(f"{base}/api/config", headers=AUTH, timeout=5).json()

        assert body["cat_enabled"] is False
        assert body["person_enabled"] is True

    def test_missing_targets_key_errors_instead_of_guessing(self, server):
        """配置缺项时报错，不要摆一份代码里的默认值当读到的结果

        面板摆出来的两个「开」会被读成树莓派当前的设置。它跟真值可能差很远，而且
        看不出哪里不对——类别开关这条链路上，读错比读不到更麻烦。
        """
        base, config_path = server
        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        del data["detection"]["targets"]
        config_path.write_text(
            yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )

        response = requests.get(f"{base}/api/config", headers=AUTH, timeout=5)

        assert response.status_code == 500

    def test_disabling_a_target_rewrites_the_list(self, server):
        base, config_path = server

        response = requests.post(
            f"{base}/api/config", json={"cat_enabled": False}, headers=AUTH, timeout=5
        )

        assert response.status_code == 200
        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert data["detection"]["targets"] == ["person"]

    def test_toggle_keeps_the_other_target_and_canonical_order(self, server):
        """只动一个开关时，另一个类别照旧——不能顺手把它也写掉"""
        base, config_path = server
        write_targets(config_path, ["person"])

        requests.post(
            f"{base}/api/config", json={"cat_enabled": True}, headers=AUTH, timeout=5
        )

        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert data["detection"]["targets"] == ["cat", "person"]

    def test_can_disable_every_target(self, server):
        """两类都关是明确的用户选择：面板上两个开关都显示为关，不拦"""
        base, config_path = server

        requests.post(
            f"{base}/api/config",
            json={"cat_enabled": False, "person_enabled": False},
            headers=AUTH,
            timeout=5,
        )

        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert data["detection"]["targets"] == []

    def test_untouched_targets_are_not_rewritten(self, server):
        """只改阈值时，targets 那份列表原样不动"""
        base, config_path = server
        write_targets(config_path, ["person"])

        requests.post(
            f"{base}/api/config", json={"cat_confidence": 70}, headers=AUTH, timeout=5
        )

        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert data["detection"]["targets"] == ["person"]

    def test_rejects_non_boolean_flag(self, server):
        base, config_path = server

        response = requests.post(
            f"{base}/api/config", json={"cat_enabled": "yes"}, headers=AUTH, timeout=5
        )

        assert response.status_code == 400
        assert any("cat_enabled" in e for e in response.json()["errors"])
        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert data["detection"]["targets"] == ["cat", "person"]


class TestUpdateConfig:
    def test_writes_values_and_keeps_key_order(self, server):
        base, config_path = server
        before = yaml.safe_load(config_path.read_text(encoding="utf-8"))

        response = requests.post(
            f"{base}/api/config",
            json={"cat_confidence": 70, "cooldown_seconds": 45, "upload_interval": 15},
            headers=AUTH,
            timeout=5,
        )

        assert response.status_code == 200
        assert response.json()["success"] is True

        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert data["detection"]["thresholds"]["cat"] == 0.7
        assert data["detection"]["cooldown_seconds"] == 45
        assert data["r2"]["realtime_upload_interval"] == 15
        # sort_keys=False：块顺序和块内的键顺序都不应被打乱
        assert list(data.keys()) == list(before.keys())
        assert list(data["detection"].keys()) == list(before["detection"].keys())

    def test_partial_update_leaves_other_values(self, server):
        base, config_path = server

        requests.post(
            f"{base}/api/config",
            json={"cat_confidence": 80},
            headers=AUTH,
            timeout=5,
        )

        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert data["detection"]["thresholds"]["person"] == 0.5
        assert data["web"]["refresh_interval"] == 5

    def test_motion_threshold_round_trips_in_per_mille(self, server):
        """面板按千分比收发运动阈值：3‰ 落到配置里是 0.003

        除数错一个量级（0.03）就是灵敏度差 10 倍，而面板上显示的数字一模一样
        """
        base, config_path = server

        requests.post(
            f"{base}/api/config",
            json={"motion_threshold": 3},
            headers=AUTH,
            timeout=5,
        )

        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        assert data["detection"]["motion_threshold"] == 0.003

        body = requests.get(f"{base}/api/config", headers=AUTH, timeout=5).json()
        assert body["motion_threshold"] == 3

    def test_rejects_out_of_range_value(self, server):
        base, _ = server

        response = requests.post(
            f"{base}/api/config", json={"cat_confidence": 200}, headers=AUTH, timeout=5
        )

        assert response.status_code == 400
        assert any("cat_confidence" in e for e in response.json()["errors"])

    def test_rejects_non_numeric_value(self, server):
        base, _ = server

        response = requests.post(
            f"{base}/api/config",
            json={"cooldown_seconds": "abc"},
            headers=AUTH,
            timeout=5,
        )

        assert response.status_code == 400

    def test_rejects_boolean_value(self, server):
        base, _ = server

        response = requests.post(
            f"{base}/api/config",
            json={"cooldown_seconds": True},
            headers=AUTH,
            timeout=5,
        )

        assert response.status_code == 400

    def test_rejects_invalid_json(self, server):
        base, _ = server

        response = requests.post(
            f"{base}/api/config",
            data=b"not-json",
            headers={**AUTH, "Content-Type": "application/json"},
            timeout=5,
        )

        assert response.status_code == 400

    def test_rejects_oversized_body(self, server):
        base, _ = server

        response = requests.post(
            f"{base}/api/config",
            data=b"x" * (MAX_REQUEST_BODY + 1),
            headers={**AUTH, "Content-Type": "application/json"},
            timeout=5,
        )

        assert response.status_code == 413


class TestManualSave:
    """手动保存接口

    控制服务只能确认信号送到了检测进程，存图和上传是它异步做的，结果不经过这里。
    所以「进程没在跑」必须明确报错——回一个「成功」会让用户对着一个永远不会
    出现的记录等。
    """

    def test_requires_auth(self, server):
        base, _ = server

        response = requests.post(f"{base}/api/manual-save", timeout=5)

        assert response.status_code == 401

    def test_signals_detector_process(self, server, monkeypatch):
        base, _ = server
        stub_detector_pid(monkeypatch, "MainPID=4321\n")
        signals = record_signals(monkeypatch)

        response = requests.post(f"{base}/api/manual-save", headers=AUTH, timeout=5)

        assert response.status_code == 200
        assert response.json()["success"] is True
        assert signals == [(4321, signal.SIGUSR1)]

    def test_reports_error_when_detector_is_not_running(self, server, monkeypatch):
        base, _ = server
        stub_detector_pid(monkeypatch, "MainPID=0\n")
        signals = record_signals(monkeypatch)

        response = requests.post(f"{base}/api/manual-save", headers=AUTH, timeout=5)

        assert response.status_code == 409
        assert response.json()["success"] is False
        assert "未运行" in response.json()["error"]
        assert signals == []

    def test_reports_error_when_process_exits_before_signal(self, server, monkeypatch):
        """PID 刚查到、进程下一刻就退了：这是「没在跑」，不是保存成功"""
        base, _ = server
        stub_detector_pid(monkeypatch, "MainPID=4321\n")

        def gone(pid, sig):
            raise ProcessLookupError()

        monkeypatch.setattr(control_server.os, "kill", gone)

        response = requests.post(f"{base}/api/manual-save", headers=AUTH, timeout=5)

        assert response.status_code == 409

    def test_reports_error_when_systemctl_is_unavailable(self, server, monkeypatch):
        base, _ = server

        def boom(*args, **kwargs):
            raise FileNotFoundError("systemctl")

        monkeypatch.setattr(control_server.subprocess, "run", boom)

        response = requests.post(f"{base}/api/manual-save", headers=AUTH, timeout=5)

        assert response.status_code == 500


class TestReloadSignal:
    """改完配置给检测进程发 SIGHUP

    PID 查询跟手动保存共用同一个 helper，这里守住它在重构后仍然工作。
    """

    def test_config_update_signals_detector(self, server, monkeypatch):
        base, _ = server
        stub_detector_pid(monkeypatch, "MainPID=4321\n")
        signals = record_signals(monkeypatch)

        requests.post(
            f"{base}/api/config", json={"cat_confidence": 70}, headers=AUTH, timeout=5
        )

        assert signals == [(4321, signal.SIGHUP)]

    def test_no_signal_when_detector_is_stopped(self, server, monkeypatch):
        base, _ = server
        stub_detector_pid(monkeypatch, "MainPID=0\n")
        signals = record_signals(monkeypatch)

        requests.post(
            f"{base}/api/config", json={"cat_confidence": 70}, headers=AUTH, timeout=5
        )

        assert signals == []

    def test_missing_main_pid_property_sends_nothing(self, server, monkeypatch):
        """systemctl 输出里没有 MainPID 行时当作没在跑，而不是报错"""
        base, _ = server
        stub_detector_pid(monkeypatch, "")
        signals = record_signals(monkeypatch)

        requests.post(
            f"{base}/api/config", json={"cat_confidence": 70}, headers=AUTH, timeout=5
        )

        assert signals == []


class TestRealtimeFrame:
    """实时帧按需提供

    面板打开时 Worker 经隧道来拉；检测进程停写（文件陈旧）或还没有写
    过时返回 404，让 Worker 退回 R2 兜底。
    """

    def test_serves_fresh_frame(self, server, tmp_path, monkeypatch):
        base, _ = server
        monkeypatch.setattr(control_server, "REALTIME_DIR", tmp_path)
        now = time.time()
        (tmp_path / "latest.jpg").write_bytes(b"jpeg-bytes")
        os.utime(tmp_path / "latest.jpg", (now - 1, now - 1))

        response = requests.get(f"{base}/api/frame", headers=AUTH, timeout=5)

        assert response.status_code == 200
        assert response.content == b"jpeg-bytes"
        assert response.headers["Content-Type"] == "image/jpeg"

    def test_serves_fresh_metadata(self, server, tmp_path, monkeypatch):
        base, _ = server
        monkeypatch.setattr(control_server, "REALTIME_DIR", tmp_path)
        now = time.time()
        (tmp_path / "latest.json").write_text('{"width": 1640}', encoding="utf-8")
        os.utime(tmp_path / "latest.json", (now - 1, now - 1))

        response = requests.get(f"{base}/api/frame-meta", headers=AUTH, timeout=5)

        assert response.status_code == 200
        assert response.json() == {"width": 1640}

    def test_missing_frame_returns_404(self, server, tmp_path, monkeypatch):
        base, _ = server
        monkeypatch.setattr(control_server, "REALTIME_DIR", tmp_path)

        response = requests.get(f"{base}/api/frame", headers=AUTH, timeout=5)

        assert response.status_code == 404

    def test_stale_frame_returns_404(self, server, tmp_path, monkeypatch):
        """检测进程停写超过 FRAME_MAX_AGE 就不该再提供：Worker 会退回 R2 兜底"""
        base, _ = server
        monkeypatch.setattr(control_server, "REALTIME_DIR", tmp_path)
        now = time.time()
        (tmp_path / "latest.jpg").write_bytes(b"jpeg-bytes")
        os.utime(tmp_path / "latest.jpg", (now - 1000, now - 1000))

        response = requests.get(f"{base}/api/frame", headers=AUTH, timeout=5)

        assert response.status_code == 404

    def test_requires_auth(self, server, tmp_path, monkeypatch):
        base, _ = server
        monkeypatch.setattr(control_server, "REALTIME_DIR", tmp_path)
        now = time.time()
        (tmp_path / "latest.jpg").write_bytes(b"jpeg-bytes")
        os.utime(tmp_path / "latest.jpg", (now - 1, now - 1))

        response = requests.get(f"{base}/api/frame", timeout=5)

        assert response.status_code == 401


class TestSystem:
    """系统监控指标接口

    只验证鉴权和返回结构：真实数值依赖宿主机（开发机上没有 /proc 和 vcgencmd），
    那些项应该返回 null 而不是报错。
    """

    def test_requires_auth(self, server):
        base, _ = server

        response = requests.get(f"{base}/api/system", timeout=5)

        assert response.status_code == 401

    def test_returns_metrics_shape(self, server):
        base, _ = server

        body = requests.get(f"{base}/api/system", headers=AUTH, timeout=10).json()

        for key in (
            "cpu_percent",
            "mem_percent",
            "mem_used_mb",
            "mem_total_mb",
            "disk_percent",
            "disk_used_gb",
            "disk_total_gb",
            "temp_c",
            "uptime_seconds",
            "load_1m",
        ):
            assert key in body

        # 磁盘在任何机器上都能读到，值必须是数字
        assert isinstance(body["disk_percent"], (int, float))
        assert body["disk_percent"] >= 0
