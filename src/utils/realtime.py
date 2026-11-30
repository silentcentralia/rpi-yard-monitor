"""实时帧的本地中转目录

实时图不再由树莓派定时上传 R2：检测进程按 `r2.realtime_upload_interval` 把最新
帧和拍摄参数摘要写到这里的 tmpfs 目录，控制服务从这往外提供（`/api/frame`、
`/api/frame-meta`），Web Worker 在面板打开时经隧道现拉。

写入方（检测进程）和读取方（控制服务）是两个进程，必须用同一个路径，所以
集中在这里定义，不要各自写一份。

tmpfs（内存盘）：不磨损 SD 卡，重启即清空——这里只是临时中转，不是检测记录
的存储位置（那些在 `storage.local_path`）。
"""

from pathlib import Path

REALTIME_DIR = Path("/dev/shm/realtime")

LATEST_IMAGE_FILENAME = "latest.jpg"
LATEST_META_FILENAME = "latest.json"
