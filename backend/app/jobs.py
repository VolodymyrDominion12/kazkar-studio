"""Довгі операції як `Job` (Конституція ст. 7) і облік їхньої вартості (ст. 4).

API створює Job і передає його `JobRunner`-у: у продакшні це Celery, у тестах — виконання
в тому ж процесі. Обробники реєструються декоратором `@handler("kind")`.
"""

import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import CostEntry, Job
from app.providers.base import LLMResult

log = logging.getLogger(__name__)

Handler = Callable[[AsyncSession, Job], Awaitable[dict]]
HANDLERS: dict[str, Handler] = {}


def handler(kind: str):
    def deco(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn
    return deco


def _load_handlers() -> None:
    from app.assembly import service as assembly_service  # noqa: F401  (spec 007)
    from app.assets import service as assets_service  # noqa: F401  (spec 004)
    from app.generation import service as generation_service  # noqa: F401  (spec 006)
    from app.publishing import service as publishing_service  # noqa: F401  (spec 009)
    from app.script import service  # noqa: F401  (реєструє обробники spec 002)
    from app.shorts import service as shorts_service  # noqa: F401  (spec 008)
    from app.storyboard import service as storyboard_service  # noqa: F401  (spec 005)
    from app.voice import service as voice_service  # noqa: F401  (spec 003)


async def create_job(db: AsyncSession, kind: str, episode_id: int | None, payload: dict) -> Job:
    job = Job(kind=kind, episode_id=episode_id, payload=payload, status="queued", result={})
    db.add(job)
    await db.commit()
    await db.refresh(job)
    return job


def record_cost(db: AsyncSession, job: Job, res: LLMResult) -> None:
    """Кожен виклик провайдера → CostEntry (навіть $0 від Fake — щоб журнал був повний)."""
    db.add(CostEntry(provider=res.provider or "unknown", amount_usd=res.cost_usd,
                     episode_id=job.episode_id, job_id=job.id))


async def execute(job_id: int, sessions: async_sessionmaker) -> None:
    """Виконати задачу: queued → running → done | failed."""
    _load_handlers()
    async with sessions() as db:
        job = await db.get(Job, job_id)
        if job is None or job.status not in ("queued", "running"):
            return
        job.status, job.progress = "running", 0.1
        kind = job.kind  # після rollback атрибути застаріють — читаємо заздалегідь
        await db.commit()
        try:
            fn = HANDLERS[kind]
            result = await fn(db, job)
        except Exception as e:  # будь-яка помилка → failed з текстом для UI
            log.exception("Job %s (%s) failed", job_id, kind)
            await db.rollback()
            job = await db.get(Job, job_id, populate_existing=True)  # перечитати з БД
            if job is None:  # серію (і задачу каскадно) видалили під час виконання
                log.warning("Job %s зник під час виконання — серію видалено?", job_id)
                return
            job.status, job.error = "failed", str(e)[:2000] or e.__class__.__name__
            await db.commit()
            return
        job.status, job.progress, job.result = "done", 1.0, result or {}
        await db.commit()


class JobRunner(Protocol):
    async def submit(self, job_id: int) -> None: ...


class CeleryRunner:
    async def submit(self, job_id: int) -> None:
        from app.worker.celery_app import celery_app

        celery_app.send_task("jobs.run", args=[job_id])


class InlineRunner:
    """Виконує задачу одразу (тести, локальна розробка без воркера)."""

    def __init__(self, sessions: async_sessionmaker):
        self.sessions = sessions

    async def submit(self, job_id: int) -> None:
        await execute(job_id, self.sessions)


def get_runner() -> JobRunner:
    return CeleryRunner()
