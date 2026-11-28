"""Spec 001: серіали, серії та етапи."""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.models import Episode, Series, StageStatus
from app.pipeline import stages as pl
from app.schemas import EpisodeIn, EpisodeOut, SeriesIn, SeriesOut, SeriesPatch, StageOut

router = APIRouter(prefix="/api/v1", tags=["series"])


@router.get("/series", response_model=list[SeriesOut])
async def list_series(db: AsyncSession = Depends(get_session)):
    return (await db.scalars(select(Series).order_by(Series.id.desc()))).all()


@router.post("/series", response_model=SeriesOut, status_code=201)
async def create_series(data: SeriesIn, db: AsyncSession = Depends(get_session)):
    obj = Series(**data.model_dump())
    if obj.format == "shorts":  # US-008-03: серіал «тільки Shorts» — усе одразу 9:16
        obj.default_aspect = "9:16"
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return obj


@router.get("/series/{series_id}", response_model=SeriesOut)
async def get_series(series_id: int, db: AsyncSession = Depends(get_session)):
    obj = await db.get(Series, series_id)
    if not obj:
        raise HTTPException(404, "Серіал не знайдено")
    return obj


@router.patch("/series/{series_id}", response_model=SeriesOut)
async def patch_series(series_id: int, data: SeriesPatch, db: AsyncSession = Depends(get_session)):
    obj = await db.get(Series, series_id)
    if not obj:
        raise HTTPException(404, "Серіал не знайдено")
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(obj, k, v)
    if obj.format == "shorts":
        obj.default_aspect = "9:16"
    await db.commit()
    await db.refresh(obj)
    return obj


@router.delete("/series/{series_id}", status_code=204)
async def delete_series(series_id: int, db: AsyncSession = Depends(get_session)):
    obj = await db.get(Series, series_id)
    if obj:
        await db.delete(obj)
        await db.commit()


@router.post("/series/{series_id}/episodes", response_model=EpisodeOut, status_code=201)
async def create_episode(series_id: int, data: EpisodeIn, db: AsyncSession = Depends(get_session)):
    series = await db.get(Series, series_id)
    if not series:
        raise HTTPException(404, "Серіал не знайдено")
    if series.format == "shorts":  # US-008-03, FR-008-04
        from app.shorts.service import limits

        max_s = limits()[1]
        if data.aspect and data.aspect != "9:16":
            raise HTTPException(422, "Серіал «тільки Shorts» — лише 9:16")
        if data.target_duration_s > max_s:
            raise HTTPException(422, f"Shorts — не довше {max_s:.0f} с")
    last = await db.scalar(select(func.max(Episode.number)).where(Episode.series_id == series_id))
    ep = Episode(
        series_id=series_id,
        number=(last or 0) + 1,
        title=data.title,
        target_duration_s=data.target_duration_s,
        aspect="9:16" if series.format == "shorts" else data.aspect or series.default_aspect,
    )
    db.add(ep)
    await db.flush()
    for stage, status in pl.initial_statuses().items():
        db.add(StageStatus(episode_id=ep.id, stage=stage.value, status=status.value))
    await db.commit()
    await db.refresh(ep)
    return ep


@router.get("/series/{series_id}/episodes", response_model=list[EpisodeOut])
async def list_episodes(series_id: int, db: AsyncSession = Depends(get_session)):
    if not await db.get(Series, series_id):
        raise HTTPException(404, "Серіал не знайдено")
    q = select(Episode).where(Episode.series_id == series_id).order_by(Episode.number)
    return (await db.scalars(q)).all()


@router.get("/episodes/{episode_id}", response_model=EpisodeOut)
async def get_episode(episode_id: int, db: AsyncSession = Depends(get_session)):
    ep = await db.get(Episode, episode_id)
    if not ep:
        raise HTTPException(404, "Серію не знайдено")
    return ep


async def load_statuses(db: AsyncSession, episode_id: int) -> dict[pl.Stage, pl.Status]:
    rows = (await db.scalars(select(StageStatus).where(StageStatus.episode_id == episode_id))).all()
    if not rows:
        raise HTTPException(404, "Серію не знайдено")
    return {pl.Stage(r.stage): pl.Status(r.status) for r in rows}


async def save_statuses(
    db: AsyncSession, episode_id: int, statuses: dict, commit: bool = True
) -> None:
    rows = (await db.scalars(select(StageStatus).where(StageStatus.episode_id == episode_id))).all()
    for r in rows:
        new = statuses[pl.Stage(r.stage)].value
        if new != r.status:
            r.status = new
            r.approved_at = datetime.now(UTC) if new == pl.Status.APPROVED else None
    if commit:
        await db.commit()


async def touch_stage(db: AsyncSession, episode_id: int, stage: pl.Stage) -> None:
    """Позначити, що дані етапу змінилися (без commit — у межах транзакції виклику)."""
    statuses = pl.touch(stage, await load_statuses(db, episode_id))
    await save_statuses(db, episode_id, statuses, commit=False)


async def check_stage_artifacts(db: AsyncSession, episode_id: int, stage: pl.Stage) -> None:
    """Шлюзи-артефакти: свіжий аніматик (ст. 5, FR-005-04), чисті ліцензії (ст. 6, FR-010-07)."""
    if stage == pl.Stage.ANIMATIC:
        from app.storyboard.service import animatic_problem

        problem = await animatic_problem(db, episode_id)
        if problem:
            raise pl.GateError(problem)
    if stage == pl.Stage.GENERATION:  # spec 007: монтаж — лише з обраними дублями всіх шотів
        from app.assembly.service import generation_problem

        problem = await generation_problem(db, episode_id)
        if problem:
            raise pl.GateError(problem)
    if stage == pl.Stage.ASSEMBLY:  # spec 007: свіжий фінальний рендер
        from app.assembly.service import final_problem

        problem = await final_problem(db, await db.get(Episode, episode_id))
        if problem:
            raise pl.GateError(problem)
        from app.shorts.service import format_problem  # spec 008: ліміт серіалу «тільки Shorts»

        problem = await format_problem(db, await db.get(Episode, episode_id))
        if problem:
            raise pl.GateError(problem)
    if stage == pl.Stage.SHORTS:  # spec 008: свіжі Shorts у межах ліміту
        from app.shorts.service import shorts_problem

        problem = await shorts_problem(db, await db.get(Episode, episode_id))
        if problem:
            raise pl.GateError(problem)
    if stage == pl.Stage.PUBLISH:  # Конституція ст. 6
        from app.licensing import blocking, license_check

        errors = blocking(await license_check(db, episode_id))
        if errors:
            raise pl.GateError(f"Ліцензійна перевірка: {len(errors)} проблемних асетів — "
                               "див. «Бюджет і ліцензії» серії")
        from app.publishing.service import publish_problem  # spec 009

        problem = await publish_problem(db, episode_id)
        if problem:
            raise pl.GateError(problem)


def stages_out(statuses: dict) -> list[StageOut]:
    return [
        StageOut(stage=s.value, title=pl.STAGE_TITLES_UA[s], status=statuses[s].value,
                 can_start=pl.can_start(s, statuses))
        for s in pl.ORDER
    ]


@router.get("/episodes/{episode_id}/stages", response_model=list[StageOut])
async def get_stages(episode_id: int, db: AsyncSession = Depends(get_session)):
    return stages_out(await load_statuses(db, episode_id))


@router.post("/episodes/{episode_id}/stages/{stage}/approve", response_model=list[StageOut])
async def approve_stage(episode_id: int, stage: pl.Stage, db: AsyncSession = Depends(get_session)):
    statuses = await load_statuses(db, episode_id)
    try:
        statuses = pl.approve(stage, statuses)
        await check_stage_artifacts(db, episode_id, stage)
    except pl.GateError as e:
        raise HTTPException(409, str(e)) from e
    await save_statuses(db, episode_id, statuses)
    return stages_out(statuses)


@router.post("/episodes/{episode_id}/stages/{stage}/reopen", response_model=list[StageOut])
async def reopen_stage(episode_id: int, stage: pl.Stage, db: AsyncSession = Depends(get_session)):
    statuses = pl.reopen(stage, await load_statuses(db, episode_id))
    await save_statuses(db, episode_id, statuses)
    return stages_out(statuses)
