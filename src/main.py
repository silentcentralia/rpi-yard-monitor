"""主程序入口"""

import signal
import sys
sys.path.append('/usr/lib/python3/dist-packages')

import argparse
import json
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import cv2
from picamera2 import Picamera2

from .detector import MotionDetector, YOLODetector
from .uploader import R2Uploader
from .pusher import PushClient
from .storage import LocalStorage, StorageCleaner, PendingQueue
from .utils import (
    ConfigError,
    LATEST_IMAGE_FILENAME,
    LATEST_META_FILENAME,
    REALTIME_DIR,
    load_config,
    setup_logger,
    NetworkMonitor,
    summarize_camera,
)


# 实时图像 JPEG 编码质量
REALTIME_JPEG_QUALITY = 80

# 手动保存用的目标名。它同时是 R2 key 里的一段（`{时间}_manual.jpg`）和缓存队列
# 里的任务类型（`manual_*.json`），Web 面板据此把这条记录显示成「手动保存」。
MANUAL_TARGET = "manual"

# 手动保存的置信度。没有推理过程，这个值只是让元数据结构跟检测记录保持一致；
# 面板不显示它。
MANUAL_CONFIDENCE = 1.0


class CatDetector:
    """猫检测系统主类"""

    def __init__(self, config_path: str = "config/config.yaml"):
        """初始化检测系统

        Args:
            config_path: 配置文件路径
        """
        self.config_path = config_path
        self.config = load_config(config_path)
        logging_config = self.config["logging"]
        self.logger = setup_logger(
            level=logging_config["level"],
            log_file=logging_config["file"],
        )

        # 验证环境变量
        self._validate_environment()

        # 初始化各模块
        self._init_modules()

        # 检测处理冷却追踪（按目标分别计时）
        self.last_handled_time: dict[str, datetime] = {}

        # 手动保存请求标志，由 SIGUSR1 置位、主循环消费
        self._manual_save_requested = False

        # 定时任务状态
        self._cleaner_stop = threading.Event()

    def _validate_environment(self) -> None:
        """验证环境变量是否正确配置"""
        errors = []

        # 检查 R2 凭证
        r2_access_key = os.environ.get("R2_ACCESS_KEY", "")
        r2_secret_key = os.environ.get("R2_SECRET_KEY", "")

        if not r2_access_key or r2_access_key.startswith("your_"):
            errors.append("R2_ACCESS_KEY 未配置或包含占位符")
        if not r2_secret_key or r2_secret_key.startswith("your_"):
            errors.append("R2_SECRET_KEY 未配置或包含占位符")

        # 检查推送 API Key。推送关掉时不检查：没配置密钥正是关掉它的正常状态，
        # 报出来只会淹没真正的问题。这里读 self.config 而不是 self.push_enabled，
        # 因为校验跑在 _init_modules() 之前，那个属性还没建出来。
        if self.config["push"]["enabled"]:
            push_api_key = os.environ.get("PUSH_API_KEY", "")
            if not push_api_key or push_api_key.startswith("your_"):
                errors.append("PUSH_API_KEY 未配置或包含占位符")

        if errors:
            self.logger.warning("环境变量配置问题:\n" + "\n".join(f"  - {e}" for e in errors))

    def _init_modules(self) -> None:
        """初始化各模块"""
        cam_config = self.config["camera"]
        det_config = self.config["detection"]
        storage_config = self.config["storage"]
        r2_config = self.config["r2"]
        push_config = self.config["push"]

        # 检测模块
        self.motion_detector = MotionDetector(
            threshold=det_config["motion_threshold"],
            process_width=det_config["motion_process_width"],
        )

        self.yolo_detector = YOLODetector(
            model_path=det_config["model_path"],
            thresholds=det_config["thresholds"],
            targets=det_config["targets"],
            imgsz=det_config["imgsz"],
            conf_floor=det_config["conf_floor"],
        )

        # 存储模块
        storage_path = Path(storage_config["local_path"])
        self.storage = LocalStorage(base_path=storage_path)

        # 清理器
        self.cleaner = StorageCleaner(
            detections_path=self.storage.detections_path,
            retention_days=storage_config["local_retention_days"],
        )

        # 上传模块
        self.uploader = R2Uploader(
            bucket_name=r2_config["bucket_name"],
            endpoint_url=r2_config["endpoint_url"],
        )

        # 推送模块
        self.pusher = PushClient(
            worker_url=push_config["worker_url"],
        )

        # 推送开关。关掉后既不请求 Worker，也不往重试队列写任务：写进去的任务
        # 永远等不到推送成功。图像照常上传 R2，Web 界面和检测历史不受影响。
        self.push_enabled = push_config["enabled"]

        # 摄像头
        self.camera_index = cam_config["device"]
        self.fps = cam_config["fps"]
        self.resolution = cam_config["resolution"]
        self.tuning_path = self._resolve_tuning_path(cam_config["tuning"])

        # 实时帧本地中转目录（tmpfs）。检测进程按 realtime_upload_interval
        # 把最新帧写到这里，面板打开时 Web Worker 经控制服务现拉；不再定时
        # 上传 R2（不开网页时零实时图流量）
        self.realtime_dir = REALTIME_DIR
        self.realtime_upload_interval = r2_config["realtime_upload_interval"]
        self.last_realtime_upload: Optional[datetime] = None

        self.cooldown_seconds = det_config["cooldown_seconds"]
        self.inference_interval = det_config["inference_interval"]
        self.motion_hold_seconds = det_config["motion_hold_seconds"]
        self._last_inference: Optional[datetime] = None
        self._last_motion_at: Optional[datetime] = None

        net_config = self.config["network"]
        self.network_check_interval = net_config["check_interval"]
        self.network_retry_interval = net_config["retry_interval"]
        self.max_retries = net_config["max_retries"]

        self.pending_queue = PendingQueue(storage_path)

        # 探针只用来判断树莓派能不能连外网、要不要重试 pending 队列，探测目标取
        # network.check_url（公网端点），不能拿 push worker 的 URL：页面不打开时
        # 健康检查也会每天固定打 1400+ 次 worker 请求，而且 worker 一坏还会把纯
        # R2 的上传补传一起连坐停掉
        self.network_monitor = NetworkMonitor(check_url=net_config["check_url"])

        self._last_network_check: Optional[datetime] = None
        self._last_pending_retry: Optional[datetime] = None

    @staticmethod
    def _resolve_tuning_path(tuning: Optional[str]) -> Optional[str]:
        """把配置里的摄像头调参文件解析成绝对路径

        相对路径按项目根目录解析，不依赖进程的工作目录。留空则用 libcamera
        自带的调参。路径写错时直接报错而不是静默退回默认调参：否则调参看起来
        生效了、实际没生效，排查起来比启动失败更费劲。

        Args:
            tuning: 配置中的调参文件路径，可为空

        Returns:
            调参文件的绝对路径，未配置时为 None
        """
        if not tuning:
            return None

        path = Path(tuning)
        if not path.is_absolute():
            path = Path(__file__).resolve().parent.parent / path

        if not path.is_file():
            raise FileNotFoundError(f"摄像头调参文件不存在: {path}")

        return str(path)

    def reload_config(self, signum: int = None, frame: object = None) -> None:
        """重新加载配置文件（SIGHUP 信号处理器）

        只覆盖检测参数。摄像头调参（camera.tuning）在 Picamera2 构造时生效，
        改它必须重启服务。

        配置缺项时整份新配置都不生效，进程继续按旧值跑：load_config 先把整份文件
        校验完才返回，所以这里不会读到一半才失败、留下一份半新半旧的参数，也不会
        因为一次手改坏的文件把正在跑的检测弄停。

        Args:
            signum: 信号编号（可选，用于信号处理）
            frame: 信号帧（可选，用于信号处理）
        """
        try:
            self.config = load_config(self.config_path)
            det_config = self.config["detection"]
            r2_config = self.config["r2"]

            # 更新检测模块参数（imgsz / conf_floor 是推理调用参数，改完下一次
            # 推理就生效，不需要重载模型）
            self.yolo_detector.imgsz = det_config["imgsz"]
            self.yolo_detector.conf_floor = det_config["conf_floor"]

            self.yolo_detector.update_thresholds(det_config["thresholds"])

            self.yolo_detector.update_targets(det_config["targets"])

            self.motion_detector.update_threshold(det_config["motion_threshold"])

            self.motion_detector.update_process_width(
                det_config["motion_process_width"]
            )

            self.motion_hold_seconds = det_config["motion_hold_seconds"]

            # 更新冷却时间
            self.cooldown_seconds = det_config["cooldown_seconds"]

            # 更新推理间隔
            self.inference_interval = det_config["inference_interval"]

            # 更新实时帧写入间隔
            self.realtime_upload_interval = r2_config["realtime_upload_interval"]

            # 更新推送开关
            self.push_enabled = self.config["push"]["enabled"]

            self.logger.info(f"Config reloaded from {self.config_path}")
        except Exception as e:
            self.logger.error(f"Failed to reload config: {e}")

    def request_manual_save(self, signum: int = None, frame: object = None) -> None:
        """请求保存当前画面（SIGUSR1 信号处理器）

        信号处理器里只置一个标志，存图和上传留给下一帧的主循环做：信号会在任意
        字节码位置打断主线程，在这里碰 OpenCV 或 boto3 很容易赶上它们内部拿着锁
        的时候，直接死锁。

        标志用普通布尔量而不是 threading.Event——Event.set() 要抢锁，主循环清标志
        时正握着那把锁的话，信号插进来就是自锁。布尔量的读写在 GIL 下是原子的。
        """
        self._manual_save_requested = True

    def run(self) -> None:
        """运行检测系统"""
        self.logger.info("Starting cat detection system...")

        # 注册 SIGHUP 处理器（热重载配置）
        signal.signal(signal.SIGHUP, self.reload_config)
        # 注册 SIGUSR1 处理器（Web 面板的手动保存按钮）
        signal.signal(signal.SIGUSR1, self.request_manual_save)

        self._start_cleaner_thread()
        self._recover_pending_tasks()

        # Picamera2（树莓派 5 兼容，不支持 V4L2）
        # 调参文件决定 AE 的快门/增益程序线与目标亮度，见 docs/camera-tuning.md
        if self.tuning_path:
            self.logger.info(f"Camera tuning in use: {self.tuning_path}")
        picam2 = Picamera2(tuning=self.tuning_path)
        config = picam2.create_video_configuration(
            main={"size": tuple(self.resolution), "format": "RGB888"},
            controls={"FrameRate": self.fps},
        )
        picam2.configure(config)
        picam2.start()

        self.logger.info(f"Camera started: {self.resolution} @ {self.fps} fps")

        det_config = self.config["detection"]
        self.logger.info(
            f"Detection params: model={self.yolo_detector.model_path} "
            f"imgsz={det_config['imgsz']} conf_floor={det_config['conf_floor']} "
            f"thresholds={det_config['thresholds']} "
            f"motion_threshold={det_config['motion_threshold']} "
            f"motion_process_width={det_config['motion_process_width']} "
            f"motion_hold_seconds={det_config['motion_hold_seconds']}"
        )

        frame_interval = 1.0 / self.fps
        logged_frame_info = False

        try:
            while True:
                start_time = time.time()

                self._check_network_and_retry()

                frame, metadata = self._capture_frame(picam2)
                if not logged_frame_info:
                    self.logger.info(
                        f"Camera frame: shape={frame.shape}, dtype={frame.dtype}"
                    )
                    logged_frame_info = True

                # 手动保存：请求可能来自上一帧的任意时刻，所以取到手就清标志，
                # 存的是刚拍的这一帧
                if self._manual_save_requested:
                    self._manual_save_requested = False
                    self._save_manual_frame(frame)

                # 实时帧本地刷新（供面板按需拉取）
                self._refresh_realtime_frame(frame, metadata)

                # 运动检测
                motion = self.motion_detector.analyze(frame)
                if motion.detected:
                    self._last_motion_at = datetime.now()

                # 用「最近有没有运动」而不是「这一帧有没有运动」：猫在两次闸门
                # 之间走过、或在闸门打开那帧刚好静止，按当帧判定就永远轮不到推理
                if self._motion_recent() and self._inference_due():
                    self.logger.debug(
                        f"motion blob_ratio={motion.blob_ratio:.4f} "
                        f"change_ratio={motion.change_ratio:.4f} "
                        f"blob_bbox={motion.blob_bbox} inferred"
                    )

                    # YOLO 检测
                    detections = self.yolo_detector.detect(frame)

                    if detections:
                        # 绘制检测结果
                        result_frame = self.yolo_detector.draw_detections(frame, detections)

                        # 处理每个检测
                        for det in detections:
                            self._handle_detection(frame, result_frame, det)

                # 控制帧率
                elapsed = time.time() - start_time
                sleep_time = frame_interval - elapsed
                if sleep_time > 0:
                    time.sleep(sleep_time)

        except KeyboardInterrupt:
            self.logger.info("Stopping detection system...")
        finally:
            self._cleaner_stop.set()
            picam2.stop()
            picam2.close()

    @staticmethod
    def _capture_frame(picam2: Picamera2) -> tuple[cv2.typing.MatLike, dict]:
        """抓取一帧，连同这一帧的元数据一起返回

        用 captured_request() 一次取走整条 request，图和元数据必定来自同一帧。
        不能用 capture_array() + capture_metadata() 拼：两者各自从同一个完成
        队列里弹一条，连着调拿到的是下一帧的元数据，而且会阻塞到那一帧拍完
        ——面板上的快门/增益会跟屏幕上的图对不上。

        Picamera2 的 make_array() 在不同格式/版本下可能返回 3 通道或
        4 通道（XBGR8888）图像，两种都需要兼容。

        Args:
            picam2: 已启动的 Picamera2 实例

        Returns:
            (BGR 帧, 该帧的元数据)
        """
        with picam2.captured_request() as request:
            frame = request.make_array("main")
            metadata = request.get_metadata()

        if frame.ndim == 3 and frame.shape[2] == 4:
            frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)

        return frame, metadata

    def _inference_due(self) -> bool:
        """判断当前帧是否允许执行 YOLO 推理

        限制推理频率，避免有持续运动时每帧都跑推理把 CPU 打满。
        """
        now = datetime.now()

        if self._last_inference is not None:
            elapsed = (now - self._last_inference).total_seconds()
            if elapsed < self.inference_interval:
                return False

        self._last_inference = now
        return True

    def _motion_recent(self) -> bool:
        """判断最近 motion_hold_seconds 内是否出现过运动

        运动判定按当帧画面决定，但推理闸门可能再过几秒才打开；按当帧判定的话，
        在闸门打开那一刻刚好静止的目标（慢慢走的猫、停下回头的猫）就永远不会
        被推理看到。
        """
        if self._last_motion_at is None:
            return False

        elapsed = (datetime.now() - self._last_motion_at).total_seconds()
        return elapsed <= self.motion_hold_seconds

    def _refresh_realtime_frame(
        self, frame: cv2.typing.MatLike, metadata: dict
    ) -> None:
        """把最新帧和它的拍摄参数写到本地中转目录

        树莓派不再定时向 R2 上传实时图：面板打开时由 Web Worker 经隧道从
        控制服务现拉（见 src/control/server.py 的 /api/frame）。写入间隔仍是
        realtime_upload_interval，它同时是「拉取到的画面新鲜度」的上界。

        tmpfs 目录只在检测进程里创建，控制服务读不到时不提供、Worker 退回
        R2 兜底即可，这里不需要为此做任何协调。写失败只记日志，不能带崩
        主循环。

        Args:
            frame: 当前帧（BGR 格式）
            metadata: 该帧的元数据（与图来自同一次 capture）
        """
        now = datetime.now()

        if self.last_realtime_upload is None:
            self.last_realtime_upload = now
            return

        elapsed = (now - self.last_realtime_upload).total_seconds()
        if elapsed < self.realtime_upload_interval:
            return

        # 无论成功与否都推进计时，避免写失败后每帧重试
        self.last_realtime_upload = now

        try:
            success, encoded = cv2.imencode(
                ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, REALTIME_JPEG_QUALITY]
            )
            if not success:
                self.logger.warning("Failed to encode realtime frame")
                return

            self.realtime_dir.mkdir(parents=True, exist_ok=True)
            (self.realtime_dir / LATEST_IMAGE_FILENAME).write_bytes(encoded.tobytes())
            # 摘要在图后面写，写失败也没什么可补救的：面板会拿上一轮的参数配
            # 这张新图，最多差一轮，比整个实时区断掉好
            (self.realtime_dir / LATEST_META_FILENAME).write_text(
                json.dumps(summarize_camera(metadata, frame.shape), ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as e:
            self.logger.error(f"Failed to write realtime frame: {e}")

    def _save_manual_frame(self, frame: cv2.typing.MatLike) -> None:
        """保存 Web 面板请求的当前画面

        存的是原始帧，不画检测框：这一帧上有没有框，取决于按下的那一刻 YOLO 跑没跑
        过它，纯属时间上的巧合；而手动保存的场景本来就是「画面里有意思的东西没被
        检测到」，画出来的框只会让人以为检测到了。

        不推送 Telegram：按钮是人看着面板按的，此刻人就在页面前面，再推一条通知
        没有意义。上传失败则进缓存队列补传，否则这条记录会从 R2（也就是面板）里
        彻底消失——本地文件只留 local_retention_days 天，等不到下次网络恢复。

        文件名精确到秒，同一秒内按下两次会互相覆盖成一条。这两张图相差不到一秒、
        画面基本一样，少一条记录比文件名格式变复杂（R2 key 的格式是树莓派和
        Worker 之间的约定）划算。
        """
        now = datetime.now()
        local_path = self.storage.save_detection_image(frame, MANUAL_TARGET, now)

        try:
            self.uploader.upload_detection_image(
                image_path=local_path,
                target=MANUAL_TARGET,
                confidence=MANUAL_CONFIDENCE,
                timestamp=now,
            )
        except Exception as e:
            self.logger.error(f"Failed to upload manual image: {e}")
            self.pending_queue.add_upload_task(
                image_path=local_path,
                target=MANUAL_TARGET,
                confidence=MANUAL_CONFIDENCE,
                timestamp=now,
                task_type=MANUAL_TARGET,
            )

    def _handle_detection(
        self,
        original_frame: cv2.typing.MatLike,
        result_frame: cv2.typing.MatLike,
        detection: dict,
    ) -> None:
        """处理检测结果

        Args:
            original_frame: 原始帧
            result_frame: 标注后的帧
            detection: 检测结果
        """
        target = detection["class_name"]
        confidence = detection["confidence"]
        now = datetime.now()

        if self._is_in_cooldown(target, now):
            self.logger.debug(f"Skipping push for {target}: in cooldown")
            return

        # 冷却按"处理过"推进，而不是按"推送成功"推进。按后者的话，推送一旦关掉
        # 或者一直失败，冷却就彻底失效：有持续运动时每个推理间隔都重新存图、重新上传
        self.last_handled_time[target] = now

        local_path = self.storage.save_detection_image(result_frame, target, now)

        upload_success = False
        image_key = None

        try:
            image_key = self.uploader.upload_detection_image(
                image_path=local_path,
                target=target,
                confidence=confidence,
                timestamp=now,
            )
            upload_success = True
        except Exception as e:
            self.logger.error(f"Failed to upload to R2: {e}")
            self.pending_queue.add_upload_task(
                image_path=local_path,
                target=target,
                confidence=confidence,
                timestamp=now,
            )

        if not self.push_enabled:
            self.logger.debug(f"Push disabled, skipping notification: {target}")
            return

        if upload_success and image_key:
            push_success = self.pusher.push_detection(
                target=target,
                confidence=confidence,
                image_key=image_key,
                timestamp=now,
            )

            if not push_success:
                # 推送失败，加入缓存队列（保留 image_key）
                self.logger.warning("Push failed, adding to pending queue")
                self.pending_queue.add_push_task(
                    image_path=local_path,
                    target=target,
                    confidence=confidence,
                    timestamp=now,
                    image_key=image_key,
                )

    def _is_in_cooldown(self, target: str, now: datetime) -> bool:
        """检查是否在冷却期"""
        last_time = self.last_handled_time.get(target)
        if last_time is None:
            return False

        elapsed = (now - last_time).total_seconds()
        return elapsed < self.cooldown_seconds

    def _recover_pending_tasks(self) -> None:
        """启动时恢复缓存队列中的任务"""
        pending_tasks = self.pending_queue.get_pending_tasks()

        if not pending_tasks:
            self.logger.debug("No pending tasks to recover")
            return

        # 检测网络状态
        if not self.network_monitor.is_online():
            self.logger.warning("Network offline, pending tasks will retry later")
            return

        self.logger.info(
            f"Found {len(pending_tasks)} pending tasks, attempting recovery..."
        )
        self._process_pending_tasks(pending_tasks)

    def _process_pending_tasks(
        self, pending_tasks: Optional[list[dict]] = None
    ) -> None:
        """逐个重试缓存任务

        Args:
            pending_tasks: 待处理任务列表（默认重新读取队列）
        """
        if pending_tasks is None:
            pending_tasks = self.pending_queue.get_pending_tasks()

        for task in pending_tasks:
            task_file = task["task_file_path"]

            retries = self.pending_queue.get_retry_count(task_file)
            if retries >= self.max_retries:
                self.logger.warning(f"Skipping task with max retries: {task_file.name}")
                self.pending_queue.remove_task(task_file)
                continue

            success = self._retry_task(task)

            if success:
                self.pending_queue.remove_task(task_file)
            else:
                self.pending_queue.increment_retry(task_file)

    def _retry_task(self, task: dict) -> bool:
        """重试单个缓存任务

        Args:
            task: 任务数据

        Returns:
            True 如果任务已处理完（成功或已无重试意义），应从队列移除
        """
        task_type = task["type"]
        image_path = Path(task["image_path"])
        target = task["target"]
        confidence = task["confidence"]
        timestamp = datetime.fromisoformat(task["timestamp"])
        image_key = task.get("image_key")

        # 推送关闭时，队列里等着的通知已经没有意义（要通知的时机早过了）
        if not self.push_enabled and task_type == "push":
            self.logger.info(f"Push disabled, discarding push task: {target}")
            return True

        # 已有 image_key 的 push 任务不依赖本地文件
        if not image_key and not image_path.exists():
            self.logger.warning(f"Local image not found, discarding task: {image_path}")
            return True

        # 手动保存的任务补传完图像就结束，不推送：按下按钮的那一刻人就在面板前面，
        # 事后补一条 Telegram 通知没有意义。上传成功但没补上推送不等于失败，
        # 照常从队列里移除。
        if task_type == MANUAL_TARGET:
            try:
                self.uploader.upload_detection_image(
                    image_path=image_path,
                    target=target,
                    confidence=confidence,
                    timestamp=timestamp,
                )
                self.logger.info("Retry manual save upload succeeded")
                return True
            except Exception as e:
                self.logger.error(f"Retry manual save upload failed: {e}")
                return False

        if not image_key:
            try:
                image_key = self.uploader.upload_detection_image(
                    image_path=image_path,
                    target=target,
                    confidence=confidence,
                    timestamp=timestamp,
                )
                self.logger.info(f"Retry upload succeeded: {image_key}")
            except Exception as e:
                self.logger.error(f"Retry upload failed: {e}")
                return False

        # 上传任务补传完就结束：推送关闭时不必再造一个推送任务出来
        if not self.push_enabled:
            self.logger.info(f"Push disabled, retry upload completed: {target}")
            return True

        push_success = self.pusher.push_detection(
            target=target,
            confidence=confidence,
            image_key=image_key,
            timestamp=timestamp,
        )

        if push_success:
            self.logger.info(f"Retry push succeeded: {target}")
            return True

        if task_type == "upload":
            # 上传已成功，转成 push 任务保留 image_key 稍后继续重试
            self.logger.warning(
                f"Retry push failed, keeping image_key for later: {target}"
            )
            self.pending_queue.add_push_task(
                image_path=image_path,
                target=target,
                confidence=confidence,
                timestamp=timestamp,
                image_key=image_key,
            )
            return True

        self.logger.warning(f"Retry push failed: {target}")
        return False

    def _check_network_and_retry(self) -> None:
        """定期检测网络状态并重试缓存任务"""
        now = datetime.now()

        if self._is_due(self._last_network_check, self.network_check_interval, now):
            self._last_network_check = now

            if self.network_monitor.check_recovery():
                self.logger.info("Network recovered, retrying pending tasks...")
                self._process_pending_tasks()

        # 网络在线时按固定间隔重试，否则任务只能等到下一次断网恢复才有机会
        if self._is_due(self._last_pending_retry, self.network_retry_interval, now):
            self._last_pending_retry = now

            # 先清理：坏掉的任务文件读不出来，若不先删掉就永远留在队列里，
            # 每轮都被重新读取并报错
            self.pending_queue.cleanup_expired_tasks(self.max_retries)

            if (
                self.pending_queue.get_pending_tasks()
                and self.network_monitor.is_online()
            ):
                self._process_pending_tasks()

    @staticmethod
    def _is_due(last_run: Optional[datetime], interval: float, now: datetime) -> bool:
        """判断距离上次执行是否已经达到间隔"""
        if last_run is None:
            return True
        return (now - last_run).total_seconds() >= interval

    def _start_cleaner_thread(self) -> None:
        """启动清理线程（启动时清理一次，之后每天定时清理）"""
        def cleaner_loop():
            while not self._cleaner_stop.is_set():
                try:
                    self.cleaner.cleanup()
                except Exception as e:
                    self.logger.error(f"Storage cleanup failed: {e}")

                # 休眠到下一个清理时间点（可被停止事件提前唤醒）
                self._cleaner_stop.wait(self.cleaner.seconds_until_next_run())

        thread = threading.Thread(target=cleaner_loop, daemon=True)
        thread.start()
        self.logger.info("Storage cleaner thread started")


def main():
    """主函数"""
    parser = argparse.ArgumentParser(description="Cat Detection System")
    parser.add_argument(
        "-c",
        "--config",
        default="config/config.yaml",
        help="Configuration file path",
    )
    args = parser.parse_args()

    try:
        detector = CatDetector(config_path=args.config)
    except ConfigError as e:
        # 走到这里时 logger 还没建起来（配置正是它读的），只能直接写 stderr：
        # 一条说清缺了什么的错误，比 systemd 日志里一页 traceback 有用
        print(f"启动失败：{e}", file=sys.stderr)
        sys.exit(1)

    detector.run()


if __name__ == "__main__":
    main()