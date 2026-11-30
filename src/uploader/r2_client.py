"""R2 上传客户端模块"""

import json
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from datetime import datetime
from pathlib import Path

from ..utils.config_loader import get_r2_credentials
from ..utils.logger import get_logger


class R2Uploader:
    """Cloudflare R2 上传客户端"""

    def __init__(
        self,
        bucket_name: str,
        endpoint_url: str,
    ):
        """
        Args:
            bucket_name: R2 存储桶名称
            endpoint_url: R2 endpoint URL

        Raises:
            ValueError: 如果凭证为空
        """
        self.bucket_name = bucket_name
        self.endpoint_url = endpoint_url
        self.logger = get_logger()

        credentials = get_r2_credentials()

        # 验证凭证
        if not credentials["access_key"] or not credentials["secret_key"]:
            raise ValueError(
                "R2 凭证未配置，请设置 R2_ACCESS_KEY 和 R2_SECRET_KEY 环境变量"
            )

        # 检测占位符值
        if credentials["access_key"].startswith("your_") or credentials["secret_key"].startswith("your_"):
            raise ValueError(
                "R2 凭证包含占位符值，请配置真实的访问密钥"
            )

        self.client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=credentials["access_key"],
            aws_secret_access_key=credentials["secret_key"],
            config=Config(
                signature_version="s3v4",
                retries={"max_attempts": 3, "mode": "standard"},
            ),
        )

    def upload_detection_image(
        self,
        image_path: Path,
        target: str,
        confidence: float,
        timestamp: datetime,
    ) -> str:
        """上传检测图像到 R2

        Args:
            image_path: 本地图像路径
            target: 检测目标（cat/person）
            confidence: 置信度
            timestamp: 时间戳

        Returns:
            R2 对象 key
        """
        date_str = timestamp.strftime("%Y-%m-%d")
        time_str = timestamp.strftime("%H-%M-%S")
        image_key = f"detections/{date_str}/{time_str}_{target}.jpg"
        meta_key = f"detections/{date_str}/{time_str}_{target}.json"

        # 上传图像
        self._upload_file(image_path, image_key)

        # 上传元数据
        metadata = {
            "target": target,
            "confidence": confidence,
            "timestamp": timestamp.isoformat(),
            "image_key": image_key,
        }
        self._upload_json(metadata, meta_key)

        self.logger.info(f"Uploaded detection image: {image_key}")
        return image_key

    def _upload_file(
        self,
        file_path: Path,
        key: str,
        content_type: str = "image/jpeg",
    ) -> None:
        """上传文件到 R2"""
        try:
            self.client.upload_file(
                str(file_path),
                self.bucket_name,
                key,
                ExtraArgs={"ContentType": content_type},
            )
        except ClientError as e:
            self.logger.error(f"Failed to upload file to R2: {e}")
            raise

    def _upload_json(
        self,
        data: dict,
        key: str,
    ) -> None:
        """上传 JSON 数据到 R2"""
        try:
            self.client.put_object(
                Bucket=self.bucket_name,
                Key=key,
                Body=json.dumps(data, ensure_ascii=False),
                ContentType="application/json",
            )
        except ClientError as e:
            self.logger.error(f"Failed to upload JSON to R2: {e}")
            raise