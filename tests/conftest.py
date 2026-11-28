"""Спільні фікстури: SQLite-база, створена міграціями Alembic, і HTTP-клієнт до застосунку (T8)."""

from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from moto.server import ThreadedMotoServer
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import jobs, storage
from app.config import get_settings
from app.db import get_session
from app.main import app

BACKEND = Path(__file__).resolve().parent.parent / "backend"


@pytest.fixture
def db_url(tmp_path) -> str:
    """Порожня SQLite-база, доведена міграціями до head (перевіряє і T5)."""
    url = f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
    return url


@pytest.fixture(scope="session")
def s3_endpoint():
    """Один локальний S3-сервер (moto) на всю тестову сесію."""
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0)
    server.start()
    host, port = server.get_host_and_port()
    yield f"http://{host}:{port}"
    server.stop()


@pytest.fixture
def media(s3_endpoint, monkeypatch, tmp_path):
    monkeypatch.setenv("YOUTUBE_TOKEN_FILE", str(tmp_path / "secrets" / "youtube_token.json"))
    monkeypatch.setenv("S3_ENDPOINT", s3_endpoint)
    monkeypatch.setenv("S3_BUCKET", "test-media")
    get_settings.cache_clear()
    storage.client.cache_clear()
    storage.ensure_bucket()
    yield storage
    get_settings.cache_clear()
    storage.client.cache_clear()


@pytest.fixture
async def client(db_url, media):
    engine = create_async_engine(db_url)

    @event.listens_for(engine.sync_engine, "connect")
    def _fk_on(dbapi_conn, _):  # SQLite вмикає ON DELETE CASCADE лише з цим PRAGMA
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def _session():
        async with sessions() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    app.state.test_sessions = sessions  # прямий доступ до БД із тестів
    # Задачі виконуються одразу, без Celery
    app.dependency_overrides[jobs.get_runner] = lambda: jobs.InlineRunner(sessions)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c
    app.dependency_overrides.clear()
    await engine.dispose()


@pytest.fixture
async def series(client) -> dict:
    r = await client.post("/api/v1/series", json={"title": "Пригоди Їжачка"})
    assert r.status_code == 201
    return r.json()


@pytest.fixture
async def episode(client, series) -> dict:
    r = await client.post(f"/api/v1/series/{series['id']}/episodes", json={"title": "Ранок"})
    assert r.status_code == 201
    return r.json()
