"""Spec 006: REST генерації руху. Усі платні запуски — лише після затвердженого аніматика (ст. 5)."""

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import budget, jobs, storage
from app.api.script import require_stage, start_job
from app.db import get_session
from app.generation import prompts
from app.generation import service as gen
from app.models import Asset, Episode, Shot, Take
from app.pipeline import stages as pl
from app.providers import registry
from app.schemas import (
    ForecastOut,
    GenerateIn,
    JobOut,
    TakeOut,
    TestRunIn,
    VideoModelOut,
)
from app.script.service import episode_shots

router = APIRouter(prefix="/api/v1", tags=["generation"])


def video_models() -> list[VideoModelOut]:
    provider = registry.get("video")
    models = provider.models() if hasattr(provider, "models") else []
    if not models:
        return [VideoModelOut(key="fake", title="Fake (тест)", usd_per_s=0.10, license="test",
                              commercial_ok=False)]
    return [VideoModelOut(key=m.key, title=m.title, usd_per_s=m.usd_per_s, license=m.license,
                          commercial_ok=m.commercial_ok) for m in models]


def _check_models(keys: list[str] | None) -> None:
    allowed = {m.key for m in video_models()}
    bad = [k for k in keys or [] if k not in allowed and allowed != {"fake"}]
    if bad:
        raise HTTPException(422, f"Невідомі моделі: {', '.join(bad)}. Доступні: "
                                 f"{', '.join(sorted(allowed))}")


async def _episode(db: AsyncSession, episode_id: int) -> Episode:
    ep = await db.get(Episode, episode_id)
    if not ep:
        raise HTTPException(404, "Серію не знайдено")
    return ep


async def takes_out(db: AsyncSession, takes: list[Take]) -> list[TakeOut]:
    ids = {t.shot_id for t in takes}
    codes = dict((await db.execute(select(Shot.id, Shot.code).where(Shot.id.in_(ids)))).all()) \
        if ids else {}
    return [TakeOut(id=t.id, shot_id=t.shot_id, shot_code=codes.get(t.shot_id, ""),
                    branch=t.branch, provider=t.provider, model=t.model, status=t.status,
                    duration_s=t.duration_s, cost_usd=t.cost_usd, seed=t.seed,
                    test_run=t.test_run, error=t.error, params=t.params or {})
            for t in takes]


@router.get("/video/models", response_model=list[VideoModelOut])
async def list_video_models():
    """FR-006-05: моделі поточного відеопровайдера з ціною й ліцензією."""
    return video_models()


@router.get("/episodes/{episode_id}/generation/forecast", response_model=ForecastOut)
async def forecast(episode_id: int, models: list[str] | None = Query(default=None),
                   takes: int = Query(default=1, ge=1, le=4),
                   db: AsyncSession = Depends(get_session)):
    """FR-006-04 + FR-006-07: прогноз серії й попередження стабільності."""
    await _episode(db, episode_id)
    _check_models(models)
    payload = {"models": models, "takes": takes}
    est = await gen.estimate(db, episode_id, payload)
    model_key = (models or [None])[0] or ""
    multiplier = await budget.video_take_multiplier(db, model_key)
    planned = await gen.plan(db, episode_id, payload)
    shots = await episode_shots(db, episode_id)
    stability = {s.code: w for s in shots if s.branch != "C"
                 if (w := prompts.stability_warnings(s.action, s.camera))}
    return ForecastOut(estimate_usd=est, take_multiplier=multiplier,
                       expected_usd=round(est * multiplier / takes, 2),
                       shots=len({p.shot.id for p in planned}), stability=stability)


@router.post("/episodes/{episode_id}/generation/test", response_model=JobOut, status_code=202)
async def test_three_shots(episode_id: int, data: TestRunIn,
                           db: AsyncSession = Depends(get_session),
                           runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """US-006-01: крупний, загальний і динамічний шоти на 1–3 моделях."""
    await _episode(db, episode_id)
    await require_stage(db, episode_id, pl.Stage.GENERATION)
    _check_models(data.models)
    return await start_job(db, runner, "generation.shots", episode_id,
                           {"test_run": True, "models": data.models, "takes": 1})


@router.post("/episodes/{episode_id}/generation/run", response_model=JobOut, status_code=202)
async def run_generation(episode_id: int, data: GenerateIn | None = None,
                         db: AsyncSession = Depends(get_session),
                         runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """US-006-02 (уся серія) / US-006-03 (перегенерація окремих шотів іншою моделлю чи seed)."""
    await _episode(db, episode_id)
    await require_stage(db, episode_id, pl.Stage.GENERATION)
    data = data or GenerateIn()
    _check_models(data.models)
    return await start_job(db, runner, "generation.shots", episode_id, data.model_dump())


@router.get("/episodes/{episode_id}/takes", response_model=list[TakeOut])
async def list_takes(episode_id: int, db: AsyncSession = Depends(get_session)):
    await _episode(db, episode_id)
    q = (select(Take).join(Shot, Take.shot_id == Shot.id).where(Shot.episode_id == episode_id)
         .order_by(Shot.order, Take.id))
    return await takes_out(db, list((await db.scalars(q)).all()))


async def _take(db: AsyncSession, take_id: int) -> Take:
    t = await db.get(Take, take_id)
    if not t:
        raise HTTPException(404, "Дубль не знайдено")
    return t


@router.post("/takes/{take_id}/select", response_model=TakeOut)
async def select_take(take_id: int, db: AsyncSession = Depends(get_session)):
    """US-006-03."""
    t = await _take(db, take_id)
    if t.status not in ("done", "selected", "rejected") or t.asset_id is None:
        raise HTTPException(409, "Обрати можна лише готовий дубль")
    await gen.select_take(db, t)
    await db.commit()
    return (await takes_out(db, [t]))[0]


@router.post("/takes/{take_id}/reject", response_model=TakeOut)
async def reject_take(take_id: int, db: AsyncSession = Depends(get_session)):
    t = await _take(db, take_id)
    await gen.reject_take(db, t)
    await db.commit()
    return (await takes_out(db, [t]))[0]


@router.get("/takes/{take_id}/file")
async def take_file(take_id: int, db: AsyncSession = Depends(get_session)):
    t = await _take(db, take_id)
    if t.asset_id is None:
        raise HTTPException(404, "Дубль ще не готовий")
    asset = await db.get(Asset, t.asset_id)
    return Response(content=await storage.aget(asset.s3_key), media_type="video/mp4",
                    headers={"Cache-Control": "private, max-age=86400"})
