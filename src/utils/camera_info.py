"""摄像头状态摘要

把 Picamera2 一帧的元数据整理成 Web 面板要显示的几个字段。摘要和实时图走
同一条 R2 通路（`latest.jpg` 挨着 `latest.json`），所以它描述的一定是屏幕上
那张图，隧道断着也照样更新。

这里只做整理，不做格式化：快门写成「1/33s」还是「0.4s」是呈现问题，留在
面板那一侧，测试也就不用同时钉住两端。
"""

from typing import Optional, Sequence

# 元数据里的键名是 libcamera 的控制项名，Picamera2 原样透传。下面几个在
# libcamera 0.3（树莓派 5 上跑的版本）就有；缺席时按「没有读数」处理，
# 不补默认值。
EXPOSURE_KEY = "ExposureTime"  # 微秒
ANALOGUE_GAIN_KEY = "AnalogueGain"
DIGITAL_GAIN_KEY = "DigitalGain"
COLOUR_TEMPERATURE_KEY = "ColourTemperature"  # 开尔文


def summarize_camera(metadata: dict, frame_shape: Sequence[int]) -> dict:
    """整理一帧的拍摄参数

    Args:
        metadata: 该帧的元数据（与图来自同一次 capture）
        frame_shape: 该帧的形状（高, 宽, 通道）

    Returns:
        面板要显示的字段。取不到的项直接省略，不填 0 之类的占位值——面板
        分不出占位值和真读数。
    """
    height, width = int(frame_shape[0]), int(frame_shape[1])
    summary: dict = {"width": width, "height": height}

    # 都是按真值判断而非 `is not None`：曝光 0 微秒、色温 0K 都不是有效读数，
    # 报出去只会让人以为相机真的这么拍
    exposure = metadata.get(EXPOSURE_KEY)
    if exposure:
        summary["exposure_us"] = float(exposure)

    gain = _total_gain(metadata)
    if gain:
        summary["gain"] = gain

    temperature = metadata.get(COLOUR_TEMPERATURE_KEY)
    if temperature:
        summary["colour_temperature"] = int(temperature)

    return summary


def _total_gain(metadata: dict) -> Optional[float]:
    """把模拟增益和数字增益合成一个总增益

    两者都让画面变亮，但只有模拟增益是在读出前放大的（数字增益是把噪声一起
    放大）。用户看到的是合计值，分开显示两个数又过于细碎。
    """
    analogue = metadata.get(ANALOGUE_GAIN_KEY)
    digital = metadata.get(DIGITAL_GAIN_KEY)
    if analogue is None and digital is None:
        return None

    return float(analogue or 1.0) * float(digital or 1.0)
