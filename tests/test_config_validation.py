"""配置完整性校验测试

配置项不再有代码兜底：缺项时 load_config 必须拒绝这份配置，并把缺的那几项一次说清。
以前缺项会静默退回代码里的默认值，配置文件和进程实际用的值可以不一致，而这一点从
外面完全看不出来——`fps` 就是这么分叉的（示例写 10、树莓派上跑 1）。
"""

from pathlib import Path

import pytest
import yaml

from src.utils.config_loader import ConfigError, load_config

EXAMPLE_CONFIG = Path(__file__).resolve().parent.parent / "config/config.example.yaml"


def write_config(tmp_path, config: dict) -> str:
    """把配置写到临时文件，返回路径"""
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config, allow_unicode=True), encoding="utf-8")
    return str(path)


def load_yaml(text: str) -> dict:
    """把 full_config 生成的文本转回字典，便于增删键"""
    return yaml.safe_load(text)


class TestCompleteConfig:
    def test_complete_config_loads(self, tmp_path, full_config):
        config = load_config(write_config(tmp_path, load_yaml(full_config())))

        assert config["detection"]["inference_interval"] == 5.0

    def test_nullable_keys_accept_null(self, tmp_path, full_config):
        """camera.tuning 和 logging.file 留空是有意义的值，不是缺项"""
        config = load_config(write_config(tmp_path, load_yaml(full_config())))

        assert config["camera"]["tuning"] is None
        assert config["logging"]["file"] is None

    def test_control_section_is_optional(self, tmp_path, full_config):
        """后备通道读不出配置时要静默停用，不能让控制服务起不来

        见 fallback.load_settings 的注释：老部署的 config.yaml 里没有这一段。
        """
        config = load_yaml(full_config())
        del config["control"]

        loaded = load_config(write_config(tmp_path, config))

        assert "control" not in loaded


class TestMissingKeys:
    def test_missing_key_names_its_path(self, tmp_path, full_config):
        config = load_yaml(full_config())
        del config["detection"]["inference_interval"]

        with pytest.raises(ConfigError) as excinfo:
            load_config(write_config(tmp_path, config))

        assert "detection.inference_interval" in str(excinfo.value)

    def test_missing_section_names_every_key_in_it(self, tmp_path, full_config):
        config = load_yaml(full_config())
        del config["network"]

        with pytest.raises(ConfigError) as excinfo:
            load_config(write_config(tmp_path, config))

        message = str(excinfo.value)
        assert "network.check_url" in message
        assert "network.check_interval" in message
        assert "network.retry_interval" in message
        assert "network.max_retries" in message

    def test_all_missing_keys_are_reported_at_once(self, tmp_path, full_config):
        """一次报全：漏项常是漏了一整段，补一个跑一次太慢"""
        config = load_yaml(full_config())
        del config["detection"]["inference_interval"]
        del config["logging"]["file"]

        with pytest.raises(ConfigError) as excinfo:
            load_config(write_config(tmp_path, config))

        message = str(excinfo.value)
        assert "detection.inference_interval" in message
        assert "logging.file" in message

    def test_wrong_type_is_reported(self, tmp_path, full_config):
        config = load_yaml(full_config())
        config["camera"]["fps"] = "每秒一帧"

        with pytest.raises(ConfigError) as excinfo:
            load_config(write_config(tmp_path, config))

        assert "camera.fps" in str(excinfo.value)

    def test_thresholds_must_cover_both_classes(self, tmp_path, full_config):
        """只写一类阈值不能放过：检测器内部对缺失类别有 0.5 的兜底"""
        config = load_yaml(full_config())
        del config["detection"]["thresholds"]["person"]

        with pytest.raises(ConfigError) as excinfo:
            load_config(write_config(tmp_path, config))

        assert "detection.thresholds.person" in str(excinfo.value)

    def test_empty_file_reports_every_section(self, tmp_path):
        path = tmp_path / "config.yaml"
        path.write_text("", encoding="utf-8")

        with pytest.raises(ConfigError) as excinfo:
            load_config(str(path))

        message = str(excinfo.value)
        assert "camera" in message
        assert "network" in message


class TestExampleConfig:
    def test_example_config_is_complete(self):
        """仓库里的示例配置必须自带全部必需项

        树莓派上那份 config.yaml 是它复制来的，「该有哪些键」也只有它说得清。
        新增配置项时忘了补这一处，要到部署时才发现——这个测试把它提前到本地。
        """
        config = load_config(EXAMPLE_CONFIG)

        assert config["detection"]["inference_interval"] == 5.0
        assert config["camera"]["fps"] == 1
        assert config["network"]["check_url"] == "https://cloudflare.com/cdn-cgi/trace"
        assert config["network"]["check_interval"] == 300
