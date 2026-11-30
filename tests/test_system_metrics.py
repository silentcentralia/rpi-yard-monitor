"""系统监控指标采集模块测试

只测纯解析函数和 collect 的兜底行为，不依赖真实 /proc。
"""

from src.utils import system_metrics as sm


class TestParseCpuLine:
    def test_parses_total_and_idle(self):
        sample = "cpu  100 0 100 300 0 0 0 0 0 0\n"
        total, idle = sm._parse_cpu_line(sample)
        assert total == 500
        assert idle == 300

    def test_idle_includes_iowait(self):
        sample = "cpu  100 0 100 300 50 0 0 0 0 0\n"
        _, idle = sm._parse_cpu_line(sample)
        assert idle == 350

    def test_missing_cpu_line_returns_none(self):
        assert sm._parse_cpu_line("nothing here\n") is None

    def test_garbage_fields_return_none(self):
        assert sm._parse_cpu_line("cpu  a b c\n") is None

    def test_too_few_fields_return_none(self):
        assert sm._parse_cpu_line("cpu  1 2 3\n") is None


class TestComputeCpuPercent:
    def test_busy_cpu_is_100(self):
        before = "cpu  100 0 100 800 0 0 0 0 0 0\n"
        after = "cpu  100 0 200 800 0 0 0 0 0 0\n"
        assert sm.compute_cpu_percent(before, after) == 100.0

    def test_idle_cpu_is_0(self):
        before = "cpu  100 0 100 800 0 0 0 0 0 0\n"
        after = "cpu  100 0 100 900 0 0 0 0 0 0\n"
        assert sm.compute_cpu_percent(before, after) == 0.0

    def test_mixed_cpu(self):
        before = "cpu  100 0 100 800 0 0 0 0 0 0\n"
        after = "cpu  100 0 150 850 0 0 0 0 0 0\n"
        # 新增 100 jiffies：50 空闲 + 50 忙 → 50%
        assert sm.compute_cpu_percent(before, after) == 50.0

    def test_returns_none_on_unparseable(self):
        assert sm.compute_cpu_percent("nope\n", "cpu  1 2 3 4 0 0 0 0 0 0\n") is None

    def test_zero_delta_returns_none(self):
        sample = "cpu  1 2 3 4 0 0 0 0 0 0\n"
        assert sm.compute_cpu_percent(sample, sample) is None


class TestParseMeminfo:
    def test_parses_available(self):
        text = (
            "MemTotal:        2048000 kB\n"
            "MemFree:          100000 kB\n"
            "MemAvailable:     800000 kB\n"
        )
        data = sm._parse_meminfo(text)
        assert data["total_mb"] == 2000.0
        assert data["used_mb"] == 1218.8
        assert data["percent"] == 60.9

    def test_falls_back_to_memfree(self):
        text = "MemTotal:        1024000 kB\nMemFree:          512000 kB\n"
        data = sm._parse_meminfo(text)
        assert data["percent"] == 50.0

    def test_missing_total_returns_none(self):
        assert sm._parse_meminfo("MemFree: 100 kB\n") is None


class TestParseTemperature:
    def test_vcgencmd_format(self):
        assert sm._parse_temperature_output("temp=52.3'C") == 52.3

    def test_plain_number(self):
        assert sm._parse_temperature_output("52") == 52.0

    def test_empty_returns_none(self):
        assert sm._parse_temperature_output("") is None


class TestParseLoadavg:
    def test_first_field(self):
        assert sm._parse_loadavg("0.42 0.55 0.61 1/234 12345") == 0.42

    def test_garbage_returns_none(self):
        assert sm._parse_loadavg("abc def") is None


class TestReadUptime:
    def test_parses_seconds(self, monkeypatch):
        monkeypatch.setattr(sm, "read_text", lambda path: "12345.67 23456.89\n")
        assert sm.read_uptime() == 12345

    def test_unavailable_returns_none(self, monkeypatch):
        monkeypatch.setattr(sm, "read_text", lambda path: None)
        assert sm.read_uptime() is None


class TestReadCpuPercent:
    def test_skips_sleep_when_proc_missing(self, monkeypatch):
        monkeypatch.setattr(sm, "read_text", lambda path: None)
        assert sm.read_cpu_percent() is None


class TestCollect:
    def test_returns_all_keys_even_when_unavailable(self, monkeypatch):
        # 模拟开发机：/proc 读不到、vcgencmd 不存在，但键必须齐全
        monkeypatch.setattr(sm, "read_cpu_percent", lambda *a, **k: None)
        monkeypatch.setattr(sm, "read_memory", lambda: None)
        monkeypatch.setattr(sm, "read_temperature", lambda: None)
        monkeypatch.setattr(sm, "read_uptime", lambda: None)
        monkeypatch.setattr(sm, "read_load", lambda: None)
        monkeypatch.setattr(
            sm,
            "read_disk",
            lambda: {
                "total_gb": 100.0,
                "used_gb": 40.0,
                "percent": 40.0,
            },
        )

        metrics = sm.collect_system_metrics()

        assert set(metrics) == {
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
        }
        assert metrics["cpu_percent"] is None
        assert metrics["mem_percent"] is None
        assert metrics["disk_percent"] == 40.0
