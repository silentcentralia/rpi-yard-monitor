"""配置加载工具"""

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


class ConfigError(Exception):
    """配置文件缺少必需项"""


# 配置里必须显式写出的键（键名 -> 允许的类型，或嵌套的同构描述）。
#
# 这里只声明**结构**，不声明默认值：每个值都由 config.yaml 提供，代码里的
# `.get(键, 兜底值)` 一律去掉。原先那些兜底值（`fps`、`inference_interval`、
# `network.*` 等）已经跟配置文件分过叉——文件里少一项，进程照样起得来、按另一个
# 值跑，从外面完全看不出来。缺项直接报错，比带着一份看不出区别的配置跑起来好。
#
# control.* 不在表里：后备通道在配置读不出来时要静默停用，而不是让控制服务起不来，
# 那条路径由 fallback.load_settings 自己兜底（见它的注释）。配置里本来也写着它。
REQUIRED_CONFIG: dict[str, Any] = {
    "camera": {
        "device": int,
        "fps": (int, float),
        "resolution": list,
        "tuning": (str, type(None)),
    },
    "detection": {
        "model_path": str,
        "imgsz": int,
        "conf_floor": (int, float),
        "motion_threshold": (int, float),
        "motion_process_width": int,
        "motion_hold_seconds": (int, float),
        "cooldown_seconds": (int, float),
        "inference_interval": (int, float),
        "targets": list,
        # 两类都要写：检测器里对缺失的类别有个 0.5 的内部兜底，只写一类的话那一类
        # 会按 0.5 跑，跟配置文件上写的无关——正是要消掉的那种静默兜底
        "thresholds": {
            "cat": (int, float),
            "person": (int, float),
        },
    },
    "storage": {
        "local_path": str,
        "local_retention_days": (int, float),
    },
    "r2": {
        "bucket_name": str,
        "endpoint_url": str,
        "realtime_upload_interval": (int, float),
    },
    "push": {
        "worker_url": str,
        "enabled": bool,
    },
    "logging": {
        "level": str,
        "file": (str, type(None)),
    },
    "web": {
        "refresh_interval": (int, float),
    },
    "network": {
        "check_url": str,
        "check_interval": (int, float),
        "retry_interval": (int, float),
        "max_retries": (int, float),
    },
}


def load_config(config_path: str | Path = "config/config.yaml") -> dict[str, Any]:
    """加载配置文件，环境变量会覆盖配置文件中的占位符

    缺必需项时抛 ConfigError。校验在整份文件上做完才返回，所以热重载是「要么整份
    换掉、要么原样不动」：逐项读的时候读到一半才报错，会留下一份半新半旧的配置。
    """
    load_dotenv()

    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f) or {}

    # 替换环境变量占位符
    config = _substitute_env_vars(config)

    _validate_config(config)

    return config


def _validate_config(config: dict[str, Any]) -> None:
    """检查必需项是否齐全，缺项时汇总成一条错误抛出

    汇总而不是遇错就抛：配置文件少一项往往是漏了一整段，一次报全比补一个跑一次快。

    Args:
        config: 已加载的配置

    Raises:
        ConfigError: 有缺项或类型不对
    """
    problems = _find_problems(config, REQUIRED_CONFIG)

    if problems:
        raise ConfigError(
            "配置缺少必需项，这些值已不再有代码兜底，必须写进 config.yaml：\n"
            + "\n".join(f"  - {problem}" for problem in problems)
        )


def _find_problems(config: Any, schema: dict[str, Any], prefix: str = "") -> list[str]:
    """递归收集缺项和类型不对的键，返回完整路径

    Args:
        config: 待检查的配置片段
        schema: 该片段应有的结构
        prefix: 当前路径前缀，用于拼出 `detection.thresholds` 这样的完整路径

    Returns:
        问题描述列表，空列表表示这一片段没问题
    """
    if not isinstance(config, dict):
        return [f"{prefix or '<根>'} 应是一段配置"]

    problems = []

    for key, expected in schema.items():
        path = f"{prefix}.{key}" if prefix else key

        if key not in config:
            # 整段缺失时报出段里的每个键名而不是「network 缺失」：缺一段时照报错
            # 去补，得先知道那一段该有哪些键，否则还得回来翻这份表
            if isinstance(expected, dict):
                problems.extend(_find_problems({}, expected, path))
            else:
                problems.append(f"{path} 缺失")
        elif isinstance(expected, dict):
            problems.extend(_find_problems(config[key], expected, path))
        elif not isinstance(config[key], expected):
            problems.append(f"{path} 类型不对，应为 {_type_names(expected)}")

    return problems


def _type_names(expected: Any) -> str:
    """把 schema 里的类型描述成给人看的文字"""
    if isinstance(expected, tuple):
        return " 或 ".join(_type_names(item) for item in expected)

    return "空值" if expected is type(None) else expected.__name__


def _substitute_env_vars(config: dict | str | Any) -> dict | str | Any:
    """递归替换配置中的环境变量占位符 ${VAR_NAME}"""
    if isinstance(config, dict):
        return {k: _substitute_env_vars(v) for k, v in config.items()}
    elif isinstance(config, str):
        if config.startswith("${") and config.endswith("}"):
            var_name = config[2:-1]
            return os.environ.get(var_name, config)
        return config
    else:
        return config


def get_r2_credentials() -> dict[str, str]:
    """获取 R2 凭证"""
    return {
        "access_key": os.environ.get("R2_ACCESS_KEY", ""),
        "secret_key": os.environ.get("R2_SECRET_KEY", ""),
    }


def get_push_api_key() -> str:
    """获取推送 API Key"""
    return os.environ.get("PUSH_API_KEY", "")