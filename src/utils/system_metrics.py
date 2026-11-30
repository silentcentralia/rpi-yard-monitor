"""系统监控指标采集模块

按需读取当前值：CPU、内存、磁盘、温度、负载、运行时间。
只在被调用时现读现算，不做任何缓存，也不保存历史数据。
所有读取都带兜底：拿不到的项返回 None，由调用方决定怎么展示。
（比如非树莓派上读不到 vcgencmd 的温度，开发机上没有 /proc。）
"""

import re
import shutil
import subprocess
import time
from typing import Optional

# CPU 采样间隔（秒）。两次 /proc/stat 之间隔这么久算占用率。
# 这个接口只在面板请求时才被调用（前端默认 60 秒一次），采样窗口对总负载无感。
CPU_SAMPLE_INTERVAL = 0.2


def read_text(path: str) -> Optional[str]:
    """读取文本文件，读不到返回 None"""
    try:
        with open(path, "r") as f:
            return f.read()
    except OSError:
        return None


def _parse_cpu_line(stat_text: str) -> Optional[tuple[int, int]]:
    """从 /proc/stat 文本解析 CPU 行，返回 (总 jiffies, 空闲 jiffies)

    Args:
        stat_text: /proc/stat 的完整文本

    Returns:
        (总 jiffies, 空闲 jiffies)；解析失败返回 None
    """
    for line in stat_text.splitlines():
        if line.startswith("cpu "):
            fields = line.split()
            # fields = ['cpu', user, nice, system, idle, iowait, irq, ...]
            try:
                values = [int(x) for x in fields[1:]]
            except ValueError:
                return None
            if len(values) < 4:
                return None
            idle = values[3] + (values[4] if len(values) > 4 else 0)
            return sum(values), idle
    return None


def compute_cpu_percent(before: str, after: str) -> Optional[float]:
    """根据两次 /proc/stat 采样计算 CPU 占用率（0-100）

    Args:
        before: 前一次采样文本
        after: 后一次采样文本

    Returns:
        CPU 占用率，保留一位小数；采样不可用返回 None
    """
    first = _parse_cpu_line(before)
    second = _parse_cpu_line(after)
    if first is None or second is None:
        return None
    total_delta = second[0] - first[0]
    idle_delta = second[1] - first[1]
    if total_delta <= 0:
        return None
    return round((1 - idle_delta / total_delta) * 100, 1)


def read_cpu_percent(sample_interval: float = CPU_SAMPLE_INTERVAL) -> Optional[float]:
    """读取当前 CPU 占用率

    Args:
        sample_interval: 两次采样之间的间隔（秒）

    Returns:
        CPU 占用率（0-100），读不到 /proc 返回 None
    """
    before = read_text("/proc/stat")
    if before is None:
        return None
    time.sleep(sample_interval)
    after = read_text("/proc/stat")
    if after is None:
        return None
    return compute_cpu_percent(before, after)


def _parse_meminfo(meminfo_text: str) -> Optional[dict]:
    """从 /proc/meminfo 文本解析内存用量

    Args:
        meminfo_text: /proc/meminfo 的完整文本

    Returns:
        {total_mb, used_mb, percent}；读不到 MemTotal 返回 None
    """
    values: dict[str, int] = {}
    for line in meminfo_text.splitlines():
        key, _, rest = line.partition(":")
        try:
            values[key] = int(rest.split()[0])
        except (ValueError, IndexError):
            continue

    total_kb = values.get("MemTotal")
    if not total_kb:
        return None
    available_kb = values.get("MemAvailable") or values.get("MemFree", 0)
    used_kb = total_kb - available_kb
    return {
        "total_mb": round(total_kb / 1024, 1),
        "used_mb": round(used_kb / 1024, 1),
        "percent": round(used_kb / total_kb * 100, 1),
    }


def read_memory() -> Optional[dict]:
    """读取当前内存用量，读不到返回 None"""
    text = read_text("/proc/meminfo")
    return _parse_meminfo(text) if text is not None else None


def read_disk() -> dict:
    """读取根分区磁盘用量（GB 和百分比）"""
    usage = shutil.disk_usage("/")
    total_gb = usage.total / (1024**3)
    used_gb = usage.used / (1024**3)
    return {
        "total_gb": round(total_gb, 1),
        "used_gb": round(used_gb, 1),
        "percent": round(used_gb / total_gb * 100, 1),
    }


def _parse_temperature_output(output: str) -> Optional[float]:
    """从 vcgencmd measure_temp 的输出里解析温度

    输出形如 "temp=52.3'C"，取第一个数字。
    """
    match = re.search(r"[-+]?\d+(?:\.\d+)?", output)
    if match:
        return round(float(match.group()), 1)
    return None


def read_temperature() -> Optional[float]:
    """读取 CPU 温度（摄氏度）

    优先用树莓派的 vcgencmd，读不到再退回通用的热区文件。
    """
    try:
        result = subprocess.run(
            ["vcgencmd", "measure_temp"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if result.returncode == 0 and result.stdout.strip():
            temp = _parse_temperature_output(result.stdout)
            if temp is not None:
                return temp
    except (OSError, subprocess.SubprocessError):
        pass

    # 通用 Linux 热区：/sys/class/thermal/thermal_zone0/temp，单位毫摄氏度
    text = read_text("/sys/class/thermal/thermal_zone0/temp")
    if text is None:
        return None
    try:
        return round(int(text.strip()) / 1000, 1)
    except ValueError:
        return None


def read_uptime() -> Optional[int]:
    """读取系统运行时间（秒），读不到返回 None"""
    text = read_text("/proc/uptime")
    if text is None:
        return None
    try:
        return int(float(text.split()[0]))
    except (ValueError, IndexError):
        return None


def _parse_loadavg(loadavg_text: str) -> Optional[float]:
    """从 /proc/loadavg 文本解析 1 分钟平均负载"""
    try:
        return round(float(loadavg_text.split()[0]), 2)
    except (ValueError, IndexError):
        return None


def read_load() -> Optional[float]:
    """读取 1 分钟平均负载，读不到返回 None"""
    text = read_text("/proc/loadavg")
    return _parse_loadavg(text) if text is not None else None


def collect_system_metrics() -> dict:
    """收集当前系统监控指标

    每次调用都是现读现算，不做缓存、不保存历史。
    拿不到的项（如非树莓派上的温度、开发机上的 /proc）置 None。

    Returns:
        包含 cpu_percent / mem_* / disk_* / temp_c / uptime_seconds / load_1m 的字典
    """
    memory = read_memory()
    disk = read_disk()
    return {
        "cpu_percent": read_cpu_percent(),
        "mem_percent": memory["percent"] if memory else None,
        "mem_used_mb": memory["used_mb"] if memory else None,
        "mem_total_mb": memory["total_mb"] if memory else None,
        "disk_percent": disk["percent"],
        "disk_used_gb": disk["used_gb"],
        "disk_total_gb": disk["total_gb"],
        "temp_c": read_temperature(),
        "uptime_seconds": read_uptime(),
        "load_1m": read_load(),
    }
