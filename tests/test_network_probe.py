"""网络健康检查探针的探测地址测试

探针只用来判断树莓派能不能连外网、要不要重试 pending 队列。探测目标应取配置里的
network.check_url（公网端点），而不是 push worker 的 URL——否则页面不打开时健康
检查也会每天固定打 1400+ 次 worker 请求，而且 worker 一坏还会把纯 R2 的上传补传
一起连坐停掉（旧逻辑把「worker 可达」误当成了「树莓派在线」）。
"""

import yaml

import src.main as main


class SpyNetworkMonitor:
    """记录构造参数的 NetworkMonitor 替身"""

    def __init__(self, check_url=None):
        self.check_url = check_url


def test_network_monitor_uses_configured_check_url(monkeypatch, tmp_path, full_config):
    """探测地址来自 network.check_url，而不是 push.worker_url"""
    monkeypatch.setattr(main, "NetworkMonitor", SpyNetworkMonitor)
    # YOLODetector 构造会校验模型文件是否存在，测试里换掉
    monkeypatch.setattr(main, "YOLODetector", lambda **kwargs: None)
    monkeypatch.setenv("R2_ACCESS_KEY", "real_access_key")
    monkeypatch.setenv("R2_SECRET_KEY", "real_secret_key")

    detector = object.__new__(main.CatDetector)
    detector.config = yaml.safe_load(full_config(storage={"local_path": str(tmp_path)}))

    detector._init_modules()

    monitor = detector.network_monitor
    assert isinstance(monitor, SpyNetworkMonitor)
    assert monitor.check_url == "https://cloudflare.com/cdn-cgi/trace"
    assert monitor.check_url != detector.config["push"]["worker_url"]
