"""T9: сховище MinIO/S3 (перевіряється на локальному S3-сервері moto)."""

import pytest
from moto.server import ThreadedMotoServer

from app import storage
from app.config import get_settings


@pytest.fixture
def s3(monkeypatch):
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0)
    server.start()
    host, port = server.get_host_and_port()
    monkeypatch.setenv("S3_ENDPOINT", f"http://{host}:{port}")
    monkeypatch.setenv("S3_BUCKET", "test-media")
    get_settings.cache_clear()
    storage.client.cache_clear()
    yield storage
    server.stop()
    get_settings.cache_clear()
    storage.client.cache_clear()


def test_ensure_bucket_is_idempotent(s3):
    s3.ensure_bucket()
    s3.ensure_bucket()
    names = [b["Name"] for b in s3.client().list_buckets()["Buckets"]]
    assert names == ["test-media"]


def test_put_get_roundtrip(s3):
    s3.ensure_bucket()
    key = s3.put("episodes/1/frame.png", b"\x89PNG", "image/png")
    assert s3.get(key) == b"\x89PNG"
    head = s3.client().head_object(Bucket="test-media", Key=key)
    assert head["ContentType"] == "image/png"
    assert "episodes/1/frame.png" in s3.presigned_url(key)
    s3.delete(key)
    with pytest.raises(s3.ClientError):
        s3.get(key)


async def test_async_wrappers(s3):
    s3.ensure_bucket()
    await s3.aput("a.txt", b"hi", "text/plain")
    assert await s3.aget("a.txt") == b"hi"


async def test_startup_does_not_fail_without_minio(monkeypatch):
    monkeypatch.setenv("S3_ENDPOINT", "http://127.0.0.1:1")
    get_settings.cache_clear()
    storage.client.cache_clear()
    try:
        await storage.ensure_bucket_on_startup()  # лише попередження в лог
    finally:
        get_settings.cache_clear()
        storage.client.cache_clear()
