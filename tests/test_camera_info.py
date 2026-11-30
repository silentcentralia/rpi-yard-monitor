"""摄像头状态摘要测试

这份摘要是树莓派和面板之间的约定：面板只认这里给出的键。取不到的项必须
缺席而不是填 0——面板分不出「读数就是 0」和「没有读数」，填了就会把占位值
当成真实读数显示出来。
"""

from src.utils.camera_info import summarize_camera

FRAME_SHAPE = (1232, 1640, 3)


def test_reports_the_frame_resolution():
    info = summarize_camera({}, FRAME_SHAPE)

    assert info["width"] == 1640
    assert info["height"] == 1232


def test_reports_exposure_and_gain():
    info = summarize_camera({"ExposureTime": 30303, "AnalogueGain": 4.2}, FRAME_SHAPE)

    assert info["exposure_us"] == 30303
    assert info["gain"] == 4.2


def test_digital_gain_is_folded_into_the_total():
    """数字增益同样让画面变亮，只报模拟增益会少掉一截"""
    info = summarize_camera({"AnalogueGain": 2.0, "DigitalGain": 1.5}, FRAME_SHAPE)

    assert info["gain"] == 3.0


def test_digital_gain_alone_still_gives_a_total():
    info = summarize_camera({"DigitalGain": 1.5}, FRAME_SHAPE)

    assert info["gain"] == 1.5


def test_reports_colour_temperature():
    info = summarize_camera({"ColourTemperature": 4200}, FRAME_SHAPE)

    assert info["colour_temperature"] == 4200


def test_missing_fields_are_omitted_rather_than_zeroed():
    """libcamera 版本或传感器不给某项时，面板不该显示一个像真读数的 0"""
    info = summarize_camera({}, FRAME_SHAPE)

    assert "exposure_us" not in info
    assert "gain" not in info
    assert "colour_temperature" not in info


def test_zero_exposure_is_treated_as_absent():
    info = summarize_camera({"ExposureTime": 0}, FRAME_SHAPE)

    assert "exposure_us" not in info
