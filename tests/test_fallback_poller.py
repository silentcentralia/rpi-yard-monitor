"""后备控制通道测试

轮询线程的全部副作用（HTTP、systemctl）都通过注入的假对象验证，
不依赖网络和真实的 systemd。
"""

import logging
import time

from src.control.fallback import DEFAULT_INTERVAL, FallbackPoller, load_settings


class FakeResponse:
    """假的 requests 响应"""

    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


class FakeSession:
    """记录所有请求的假 session"""

    def __init__(self, command=None, status_code=200, raise_on=None, ttl=3600):
        self.command = command
        self.status_code = status_code
        self.raise_on = raise_on or ()
        self.ttl = ttl
        self.gets = []
        self.posts = []

    def get(self, url, **kwargs):
        self.gets.append({"url": url, **kwargs})
        if "get" in self.raise_on:
            raise ConnectionError("network down")
        return FakeResponse(
            self.status_code,
            {"command": self.command, "command_ttl_seconds": self.ttl},
        )

    def post(self, url, **kwargs):
        self.posts.append({"url": url, **kwargs})
        if "post" in self.raise_on:
            raise ConnectionError("network down")
        return FakeResponse(200, {"success": True})


class FakeRunner:
    """记录 systemctl 调用的假 runner（与 subprocess.run 一样可直接调用）"""

    def __init__(self, active=None):
        self.calls = []
        self.active = active or {}

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        if argv[1] == "is-active":
            state = self.active.get(argv[-1], "inactive")
            return type("Result", (), {"returncode": 0, "stdout": state + "\n",
                                       "stderr": ""})()
        return type("Result", (), {"returncode": 0, "stdout": "",
                                   "stderr": ""})()


def make_poller(session=None, runner=None, **kwargs):
    return FallbackPoller(
        worker_url="https://worker.example.com",
        api_key="test-key",
        session=session or FakeSession(),
        runner=runner or FakeRunner(),
        **kwargs,
    )


def command_posted(session):
    """取出回执请求的 body"""
    assert len(session.posts) == 1
    return session.posts[0]["json"]


class TestPollOnce:
    def test_sends_heartbeat_state_as_query_params(self):
        session = FakeSession()
        runner = FakeRunner({"cat-detector": "active", "cloudflared": "failed"})
        poller = make_poller(session=session, runner=runner)

        poller.poll_once()

        params = session.gets[0]["params"]
        assert params["detector"] == "active"
        assert params["tunnel"] == "failed"

    def test_returns_none_when_no_command(self):
        poller = make_poller(session=FakeSession(command=None))

        assert poller.poll_once() is None

    def test_network_failure_returns_none_without_raising(self):
        poller = make_poller(session=FakeSession(raise_on=("get",)))

        assert poller.poll_once() is None


class TestExecute:
    def test_start_runs_sudo_systemctl_start(self):
        runner = FakeRunner()
        poller = make_poller(runner=runner)
        results = []

        poller._run_service_action("start", lambda ok, msg: results.append((ok, msg)))

        assert runner.calls == [["sudo", "systemctl", "start", "cat-detector"]]
        assert results == [(True, "检测服务已启动")]

    def test_restart_tunnel_targets_cloudflared_unit(self):
        runner = FakeRunner()
        poller = make_poller(runner=runner)

        poller._run_service_action("restart-tunnel", lambda ok, msg: None)

        assert runner.calls == [["sudo", "systemctl", "restart", "cloudflared"]]

    def test_unknown_action_runs_nothing(self):
        runner = FakeRunner()
        poller = make_poller(runner=runner)
        results = []

        poller.execute({"id": "1", "action": "rm-rf"},
                       lambda ok, msg: results.append((ok, msg)))

        assert runner.calls == []
        assert results == [(False, "未知指令：rm-rf")]

    def test_failed_systemctl_reports_stderr(self):
        def failing_runner(argv, **kwargs):
            if argv[1] == "is-active":
                return type("Result", (), {"returncode": 0, "stdout": "inactive\n",
                                           "stderr": ""})()
            return type("Result", (), {"returncode": 1, "stdout": "",
                                       "stderr": "not authorized\n"})()

        poller = make_poller(runner=failing_runner)
        results = []

        poller._run_service_action("restart-tunnel",
                                  lambda ok, msg: results.append((ok, msg)))

        assert results == [(False, "not authorized")]

    def test_reports_success_after_running(self):
        session = FakeSession(command={"id": "abc", "action": "stop"})
        poller = make_poller(session=session)

        poller.poll_once()

        body = command_posted(session)
        assert body["id"] == "abc"
        assert body["ok"] is True

    def test_restart_control_reports_before_restarting(self):
        """重启控制服务会杀掉本进程，回执必须先发出去"""
        events = []

        class RecordingSession(FakeSession):
            def post(self, url, **kwargs):
                events.append("report")
                return super().post(url, **kwargs)

        class RecordingRunner(FakeRunner):
            def __call__(self, argv, **kwargs):
                events.append("sudo" if argv[0] == "sudo" else "is-active")
                return super().__call__(argv, **kwargs)

        session = RecordingSession(command={"id": "1", "action": "restart-control"})
        poller = make_poller(session=session, runner=RecordingRunner())

        poller.poll_once()

        assert "report" in events and "sudo" in events
        assert events.index("report") < events.index("sudo")


class TestAuth:
    def test_both_requests_carry_the_api_key(self):
        session = FakeSession(command={"id": "1", "action": "start"})
        poller = make_poller(session=session)

        poller.poll_once()

        assert session.gets[0]["headers"]["Authorization"] == "Bearer test-key"
        assert session.posts[0]["headers"]["Authorization"] == "Bearer test-key"


class TestDisabled:
    def test_missing_worker_url_disables_polling(self):
        """树莓派上已有的 config.yaml 没有这一段，不能因此崩溃"""
        session = FakeSession(command={"id": "1", "action": "stop"})
        poller = FallbackPoller(worker_url="", api_key="test-key", session=session)

        assert poller.poll_once() is None
        assert session.gets == []


class TestLoadSettings:
    def test_missing_section_disables_polling(self, tmp_path):
        config_path = tmp_path / "config.yaml"
        config_path.write_text("camera:\n  fps: 10\n", encoding="utf-8")

        settings = load_settings(config_path)

        assert settings["worker_url"] == ""
        assert settings["interval"] == DEFAULT_INTERVAL

    def test_reads_worker_url_and_interval(self, tmp_path):
        config_path = tmp_path / "config.yaml"
        config_path.write_text(
            "control:\n  worker_url: https://worker.example.com\n  poll_interval: 60\n",
            encoding="utf-8",
        )

        settings = load_settings(config_path)

        assert settings["worker_url"] == "https://worker.example.com"
        assert settings["interval"] == 60

    def test_unreadable_config_disables_polling(self, tmp_path):
        settings = load_settings(tmp_path / "missing.yaml")

        assert settings["worker_url"] == ""


class TestStartupLog:
    """日志是判断后备通道有没有真的启用过的唯一依据"""

    def test_logs_worker_and_interval_when_enabled(self, caplog):
        poller = make_poller(interval=300)
        poller.stop()  # 让 run() 的循环立刻退出，只验证启动那一行

        with caplog.at_level(logging.INFO):
            poller.run()

        assert any(
            "https://worker.example.com" in record.getMessage()
            and "300" in record.getMessage()
            for record in caplog.records
        )

    def test_warns_and_skips_when_disabled(self, caplog):
        poller = FallbackPoller(
            worker_url="", api_key="test-key", session=FakeSession()
        )

        with caplog.at_level(logging.WARNING):
            poller.run()

        assert any("disabled" in record.getMessage() for record in caplog.records)


class TestCommandTtlCheck:
    """轮询间隔一旦不短于指令存活时间，通道会静默失效：轮询照常 200，按钮毫无反应"""

    def test_errors_when_interval_is_not_shorter_than_ttl(self, caplog):
        session = FakeSession(command=None, ttl=300)
        poller = make_poller(session=session, interval=1800)

        with caplog.at_level(logging.ERROR):
            poller.poll_once()

        messages = [r.getMessage() for r in caplog.records]
        assert any("misconfigured" in m for m in messages)
        assert any("1800" in m and "300" in m for m in messages)

    def test_quiet_when_interval_is_shorter_than_ttl(self, caplog):
        poller = make_poller(session=FakeSession(command=None, ttl=3600), interval=1800)

        with caplog.at_level(logging.ERROR):
            poller.poll_once()

        assert caplog.records == []

    def test_errors_only_once(self, caplog):
        poller = make_poller(session=FakeSession(command=None, ttl=300), interval=1800)

        with caplog.at_level(logging.ERROR):
            poller.poll_once()
            poller.poll_once()
            poller.poll_once()

        misconfigured = [r for r in caplog.records if "misconfigured" in r.getMessage()]

        assert len(misconfigured) == 1

    def test_missing_ttl_is_not_an_error(self, caplog):
        """老版本的 Worker 不返回这个字段，不该因此报错"""
        session = FakeSession(command=None)
        session.get = lambda url, **kwargs: FakeResponse(200, {"command": None})
        poller = make_poller(session=session, interval=1800)

        with caplog.at_level(logging.ERROR):
            poller.poll_once()

        assert caplog.records == []


class TestRunLoop:
    def test_stop_ends_the_loop(self):
        poller = make_poller(interval=0.01)

        poller.start()
        poller.stop()

        assert poller._thread is None

    def test_run_survives_poll_once_raising(self):
        """轮询异常不能让线程退出：这是隧道断开时唯一的控制手段"""
        poller = make_poller(interval=0.01)
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("boom")
            return None

        poller.poll_once = flaky
        poller.start()

        deadline = time.time() + 2
        while len(calls) < 3 and time.time() < deadline:
            time.sleep(0.01)
        poller.stop()

        assert len(calls) >= 3
