"""Медіасховище MinIO / S3 (Конституція, ст. 4; specs/001 T9).

Синхронні функції для Celery-воркерів і async-обгортки для FastAPI.
"""

import asyncio
import logging
from functools import lru_cache

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import get_settings

log = logging.getLogger(__name__)


@lru_cache
def client():
    s = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=s.s3_endpoint,
        aws_access_key_id=s.s3_access_key,
        aws_secret_access_key=s.s3_secret_key,
        region_name="us-east-1",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=5,
            retries={"max_attempts": 2},
        ),
    )


def _bucket() -> str:
    return get_settings().s3_bucket


def ensure_bucket() -> None:
    """Створює бакет, якщо його ще немає (ідемпотентно)."""
    c, bucket = client(), _bucket()
    try:
        c.head_bucket(Bucket=bucket)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") not in ("404", "NoSuchBucket", "NotFound"):
            raise
        c.create_bucket(Bucket=bucket)
        log.info("Створено бакет %s", bucket)


def put(key: str, data: bytes, mime: str = "application/octet-stream") -> str:
    client().put_object(Bucket=_bucket(), Key=key, Body=data, ContentType=mime)
    return key


def get(key: str) -> bytes:
    return client().get_object(Bucket=_bucket(), Key=key)["Body"].read()


def delete(key: str) -> None:
    client().delete_object(Bucket=_bucket(), Key=key)


def presigned_url(key: str, expires_s: int = 3600) -> str:
    return client().generate_presigned_url(
        "get_object", Params={"Bucket": _bucket(), "Key": key}, ExpiresIn=expires_s
    )


async def aput(key: str, data: bytes, mime: str = "application/octet-stream") -> str:
    return await asyncio.to_thread(put, key, data, mime)


async def aget(key: str) -> bytes:
    return await asyncio.to_thread(get, key)


async def ensure_bucket_on_startup() -> None:
    """Під час старту API: MinIO недоступний — попереджаємо, але не падаємо."""
    try:
        await asyncio.to_thread(ensure_bucket)
    except (BotoCoreError, ClientError) as e:
        log.warning("MinIO недоступний, бакет не перевірено: %s", e)
