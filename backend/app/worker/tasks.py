import asyncio
import subprocess

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import get_settings
from app.worker.celery_app import celery_app


@celery_app.task(name="system.ping")
def ping() -> str:
    return "pong"


@celery_app.task(name="system.ffmpeg_version")
def ffmpeg_version() -> str:
    """Перевірка, що FFmpeg доступний у контейнері worker (потрібен для spec 005/007/008)."""
    out = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, check=False)
    return out.stdout.splitlines()[0] if out.stdout else out.stderr


async def _run_job(job_id: int) -> None:
    from app.jobs import execute

    # NullPool: кожен asyncio.run() має власний цикл подій, тож з'єднання не перевикористовуємо
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    try:
        await execute(job_id, async_sessionmaker(engine, expire_on_commit=False))
    finally:
        await engine.dispose()


@celery_app.task(name="jobs.run")
def run_job(job_id: int) -> None:
    """Універсальна задача: виконує `Job` за його типом (app.jobs.HANDLERS)."""
    asyncio.run(_run_job(job_id))


# Далі за специфікаціями:
#   voice.synthesize_episode   (003)
#   storyboard.generate_frames (005)
#   storyboard.render_animatic (005)
#   generation.run_take        (006)
#   assembly.render_final      (007)
#   shorts.render_short        (008)
#   publishing.upload_youtube  (009)
