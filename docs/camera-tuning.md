# 摄像头调参（IMX219 / Picamera2）

树莓派 ISP 的 AGC（自动曝光）不是"按需延长曝光"，而是沿一条**快门—增益程序线**走。
默认参数对暗光很保守：快门被锁在 66.7 ms 以内，目标亮度也偏低，所以傍晚肉眼看着
还亮的时候，画面已经黑下去了。

这份文档记录 `config/imx219-tuning.json` 的两处改动、怎么调、怎么验证。

## 用法

```yaml
# config/config.yaml
camera:
  tuning: config/imx219-tuning.json   # 相对项目根目录；留空则用系统默认调参
```

改完**必须重启服务**（`sudo systemctl restart cat-detector`）。Picamera2 在构造时读
调参文件，SIGHUP 热重载够不到它——`reload_config` 只覆盖检测参数。

启动日志会打印实际生效的路径，方便确认没有静默退回默认：

```
Camera tuning in use: /path/to/rpi-yard-monitor/config/imx219-tuning.json
```

## 改动内容

只动 `rpi.agc.channels[0]`（正常 AGC 通道，生产实际使用的就是它），其余三个通道
（HDR 短/长、夜间）原样保留。

### 1. 延长快门程序线

```json
"normal": {
  "shutter": [100, 10000, 30000, 60000, 66666, 125000, 250000, 500000, 1000000],
  "gain":    [1.0, 1.5, 2.0, 4.0, 10.0, 10.0, 10.0, 10.0, 10.0]
}
```

原值是 `shutter` 到 66666、`gain` 到 10.0。

AE 能用的最大曝光就是这条曲线的**最后一个元素**——libcamera
`agc_channel.cpp:computeTargetExposure` 里写的是
`maxExposureTime = exposureMode_->exposureTime.back()`。延长到 1000000 µs 后，实测
AE 在暗光下 12 帧内从 66653 µs 稳定爬到 999920 µs 并保持。

增益那列仍是 10.0（传感器上限 10.67），所以延长快门是唯一还能拿到光的方向。
附带好处：曝光换增益比抬增益噪声更低。

生产配置 `fps: 1` 会把 `FrameDurationLimits` 钉在 (1s, 1s)，曝光**物理上不可能超过
1 秒**，所以"别让运动模糊超过 1 秒"不需要额外代码，现有配置正好卡在想要的位置。

### 2. 抬高暗光下的目标亮度

```json
"y_target": [0, 0.32, 1000, 0.30, 3000, 0.21, 8000, 0.17]
```

原值 `[0, 0.16, 1000, 0.165, 10000, 0.17]`。每条曲线是 lux / 目标值交替的分段线性。

`y_target` 是按**估算 lux 索引**的，决定 AE 把画面曝到多亮。源码里
`targetY = y_target(lux) × evGain`（`agc_channel.cpp:computeGain`），而 `evGain`
来自 `ExposureValue` 控制——所以**改 `y_target` 和用 EV 补偿是同一个旋钮，把值乘 2
就是精确的 +1 EV**。这条等式与 y_target 落在哪个数值域无关。

新曲线在 ≤1000 lux 给 +1 EV，到 8000 lux 平滑回到原值。**白天（>8000 lux）完全不变**
——这正是"傍晚提亮但不影响白天"的关键，因为曲线是按 lux 索引的，可以只改暗端。

**这个量级有个独立的交叉验证**：同一文件 `rpi.lux` 段写着 `reference_lux: 800`、
`reference_Y: 11460`，而 `11460 / 65536 = 0.175`——正好等于原始 `y_target` 的 0.17。
也就是说默认调校认为"800 lux 下 Y≈0.175 就是正确曝光"，折成 8 位输出约 45/255，
本身就是偏暗的定义。所以这不是"AE 坏了"，而是它的目标就定得保守；抬到 0.32
（约 82/255）才接近通常照片的亮度。升级后重新生成时可以用这个等式反查量纲有没有变。

## 两个改动作用的区间是分开的

| | 生效条件 | 影响的时段 |
|---|---|---|
| `y_target` | AE 还有余量时 | 傍晚 |
| 快门曲线上限 | AE 撞顶后 | 更晚 |

所以**傍晚看到的变化只来自 `y_target`**；快门曲线要到更暗、AE 用尽 66.7 ms
之后才开始起作用。两个改动不会互相干扰。

## 傍晚标定流程

`y_target` 的 `0.32` 是**有依据的起点，不是标定值**。它没被验证过，因为标定它需要
"AE 还有余量"的光照——夜间 AE 全程撞在上限，而目标亮度这类旋钮在饱和状态下
测不出任何变化。傍晚是唯一能标定它的时机。

1. 挑一个"肉眼还看得清院子、但画面已经不够亮"的时刻。
2. 用下面「怎么验证 AE 到底用了什么参数」的脚本测当前调参，记下三个值：
   `ExposureTime`、`AnalogueGain`、画面均值。
3. **先判断处在哪个区间**，这决定了后面该动哪个旋钮：

   | `ExposureTime` 读数 | 含义 | 该动什么 |
   |---|---|---|
   | 停在 66653 附近 | 还在默认曲线的旧上限，**调参没生效** | 先查 `camera.tuning` 和启动日志，别调数值 |
   | 明显低于 1000000 | AE 有余量，正常 | 画面暗就抬 `y_target` |
   | 顶在 999920 附近 | 已撞 1 秒上限 | 抬 `y_target` 没用，只能加光或放宽上限 |

4. **做 A/B 对照**：把 `config/config.yaml` 的 `camera.tuning` 留空，
   `sudo systemctl restart cat-detector`，同样测一遍。两边对比才有结论。
5. 按需要改 `y_target` 的两个暗端数值（乘 2 = +1 EV），重启再测。

**亮度的锚点**：由前面 `reference_Y` 那个等式，`y_target` 0.32 对应测光均值约
**82/255**（原始 0.17 对应约 45/255）。所以别期望画面均值到 110 以上，那不是
这条曲线能给的。判断够不够亮以肉眼为准，不够就继续乘上去——硬上限是 0.9。

6. **白天再确认一次没有过曝**（安排在同一天白天或次日）：`>8000 lux` 段没改，
   理论上不受影响，但值得实测一次收尾。

### 参考量（2026-09-12 夜，0.5–0.8 lux，增益固定在 10.67）

| 曝光 | 画面均值 | 过曝像素 |
|---|---|---|
| 0.1 s | 10.1 | 0.01% |
| 0.25 s | 25.2 | 0.02% |
| 0.5 s | 43.1 | 0.04% |
| 1.0 s | 69.2 | 0.10% |

同一场景下默认调参（曝光只有 66.7 ms）均值仅 4.5，91.6% 的像素暗于 10。
部署新调参后，夜间实时图均值 68.1、过曝 0.05%。

## 怎么调

- **想更亮/更暗**：改 `y_target` 里的第 2、4、6、8 个数。乘 2 = +1 EV。
  例：`0.32 → 0.45` 约再亮半档。
- **上限**：源码里 `EvGainYTargetLimit = 0.9`，`y_target × evGain` 会被钳在 0.9。
- **想改曲线形状**：`shutter` 与 `gain` 两个数组必须等长，成对描述"在这个总曝光量上
  优先用多少快门、多少增益"。
- 只有 `normal` 这一套生效。`short` / `long` 要配合 `AeExposureMode` 控制才会被选中，
  当前代码没有设置它。

## 排障：libcamera 升级后这个文件会漂移

`config/imx219-tuning.json` 是从系统那份（`/usr/share/libcamera/ipa/rpi/pisp/imx219.json`）
复制来的完整副本，不是补丁。`apt upgrade libcamera` 若改了 schema，我们的副本会变旧。

升级后重新生成：

```bash
python3 - <<'PY'
import json, copy
SYS = "/usr/share/libcamera/ipa/rpi/pisp/imx219.json"
OUT = "config/imx219-tuning.json"
d = copy.deepcopy(json.load(open(SYS)))
ch = next(a["rpi.agc"] for a in d["algorithms"] if "rpi.agc" in a)["channels"][0]
ch["exposure_modes"]["normal"] = {
    "shutter": [100, 10000, 30000, 60000, 66666, 125000, 250000, 500000, 1000000],
    "gain":    [1.0, 1.5, 2.0, 4.0, 10.0, 10.0, 10.0, 10.0, 10.0],
}
ch["y_target"] = [0, 0.32, 1000, 0.30, 3000, 0.21, 8000, 0.17]
json.dump(d, open(OUT, "w"), indent=1)
open(OUT, "a").write("\n")
PY
```

注意这段会**重排版**：`json.dump` 把上游内联的长数组（如计量权重）展开成每行一个元素，
文件从 ~1190 行涨到 ~8800 行。功能不受影响，只是手工编辑时更难找位置。仓库里那份
保持了上游的排版，所以只有两处改动、diff 很干净；重新生成后要手工改的话，按上面
"改动内容"里的键名 grep 即可。

**不要直接改 `/usr/share` 下那份**：它在 git 之外，而且 `/usr/share` 里的文件在 dpkg
眼里不是 conffile，`apt upgrade` 会**静默覆盖**它（不像 `/etc` 会问你保留还是替换）——
备份什么时候失效的你不会知道。放进仓库用 `camera.tuning` 加载就没有这个问题。

## 怎么验证 AE 到底用了什么参数

要看 AE 实际选的曝光/增益，得独占摄像头，所以先停检测服务（**记得拉回来**）：

```bash
sudo systemctl stop cat-detector
python3 - <<'PY'
import sys; sys.path.append("/usr/lib/python3/dist-packages")
from picamera2 import Picamera2
p = Picamera2(tuning="config/imx219-tuning.json")
p.configure(p.create_video_configuration(
    main={"size": (1640, 1232), "format": "RGB888"}, controls={"FrameRate": 1}))
p.start()
for i in range(12):
    f = p.capture_array(); m = p.capture_metadata()
    print(i, m["ExposureTime"], round(m["AnalogueGain"], 2),
          round(m.get("Lux", 0), 3), round(float(f[..., 1].mean()), 1))
p.stop(); p.close()
PY
sudo systemctl start cat-detector
```

**采样要够长**：控制指令有大约 **5 帧**延迟才在 metadata 里反映出来（1 fps 下即 5 秒）。
少于 10 帧很容易读到上一档的旧值，得出错误结论。

判读：`ExposureTime` 停在 66653 附近 = 还在默认曲线的旧上限（调参没生效）；
停在其他某个值不动 = AE 收敛到该点（正常）。
