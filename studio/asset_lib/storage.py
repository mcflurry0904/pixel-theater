"""Immutable, content-addressed PNGs in a pre-existing S3 bucket."""

import os
from urllib.parse import urlsplit

from .errors import LibraryError


def configuration():
    names = ("S3_ENDPOINT_URL", "S3_BUCKET", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY")
    values = [os.getenv(name, "").strip() for name in names]
    for name, value in zip(names, values):
        if not value:
            raise LibraryError(f"缺少环境变量 {name}")
    try:
        url = urlsplit(values[0])
        if not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError
        if url.scheme not in ("http", "https") or url.port == 0:
            raise ValueError
    except ValueError:
        raise LibraryError("S3_ENDPOINT_URL 地址无效，请使用不含凭证的 S3 API 地址") from None
    return values


def _client(endpoint, key, secret):
    try:
        import boto3
        from botocore.config import Config
    except ImportError:
        raise LibraryError("缺少 S3 驱动，请安装 studio/asset_lib/requirements.txt") from None
    return boto3.client(
        "s3", endpoint_url=endpoint, region_name=os.getenv("S3_REGION") or "us-east-1",
        aws_access_key_id=key, aws_secret_access_key=secret,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                      connect_timeout=10, read_timeout=30, retries={"max_attempts": 2},
                      request_checksum_calculation="when_required"),
    )


def _status(exc):
    return getattr(exc, "response", {}).get("ResponseMetadata", {}).get("HTTPStatusCode")


def _put_once(client, bucket, key, png):
    try:
        client.head_object(Bucket=bucket, Key=key)
        return False
    except Exception as exc:
        if _status(exc) != 404:
            raise
    try:
        client.put_object(Bucket=bucket, Key=key, Body=png, ContentType="image/png", IfNoneMatch="*")
    except Exception as exc:
        if _status(exc) == 412:  # Another uploader won the conditional write.
            return False
        raise
    return True


def upload(assets):
    endpoint, bucket, key, secret = configuration()
    objects = {}
    for asset in assets:
        digest = asset["sha256"]
        path = f"sha256/{digest[:2]}/{digest}.pixel.png"
        asset["s3_key"] = path
        objects[path] = asset["png"]
    try:
        client = _client(endpoint, key, secret)
        try:
            return sum(_put_once(client, bucket, path, png) for path, png in objects.items())
        finally:
            client.close()
    except LibraryError:
        raise
    except Exception:
        raise LibraryError("S3 读取或上传失败，请检查端点、桶、区域、凭证与读写权限") from None
