"""Spec 002: REST для сценарію, таблиці шотів і задач."""

import difflib

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import jobs
from app.api.series import load_statuses, touch_stage
from app.db import get_session
from app.models import Episode, Job, Scene, ScriptVersion, Shot
from app.pipeline import stages as pl
from app.schemas import (
    IdeaIn,
    JobOut,
    ReorderIn,
    SceneOut,
    ScriptDiffOut,
    ScriptVersionIn,
    ScriptVersionOut,
    ShotFields,
    ShotlistGenerateIn,
    ShotOut,
    ShotTableOut,
)
from app.script import service

router = APIRouter(prefix="/api/v1", tags=["script"])


async def _episode(db: AsyncSession, episode_id: int) -> Episode:
    ep = await db.get(Episode, episode_id)
    if not ep:
        raise HTTPException(404, "Серію не знайдено")
    return ep


async def require_stage(db: AsyncSession, episode_id: int, stage: pl.Stage) -> None:
    """FR-001-05: єдина точка перевірки шлюзів."""
    statuses = await load_statuses(db, episode_id)
    if not pl.can_start(stage, statuses):
        missing = [pl.STAGE_TITLES_UA[s] for s in pl.required_before(stage)
                   if statuses.get(s) != pl.Status.APPROVED]
        raise HTTPException(409, "Спершу затвердіть: " + ", ".join(missing))


async def start_job(db: AsyncSession, runner: jobs.JobRunner, kind: str,
                    episode_id: int | None, payload: dict) -> Job:
    """Створити задачу; якщо прогноз перевищує ліміт — `needs_confirmation` (FR-010-04)."""
    from app import budget

    estimate, reason = await budget.check(db, kind, episode_id, payload)
    job = await jobs.create_job(db, kind, episode_id, {**payload, "estimate_usd": estimate})
    if reason:
        job.status = "needs_confirmation"
        job.result = {"estimate_usd": estimate, "reason": reason}
        await db.commit()
        return job
    await runner.submit(job.id)
    await db.refresh(job)
    return job


# --- Сценарій ------------------------------------------------------------------

@router.get("/episodes/{episode_id}/script/versions", response_model=list[ScriptVersionOut])
async def list_versions(episode_id: int, db: AsyncSession = Depends(get_session)):
    await _episode(db, episode_id)
    q = (select(ScriptVersion).where(ScriptVersion.episode_id == episode_id)
         .order_by(ScriptVersion.id.desc()))
    return (await db.scalars(q)).all()


@router.post("/episodes/{episode_id}/script/versions", response_model=ScriptVersionOut,
             status_code=201)
async def save_version(episode_id: int, data: ScriptVersionIn,
                       db: AsyncSession = Depends(get_session)):
    """US-002-02: ручна правка = нова версія."""
    await _episode(db, episode_id)
    v = await service.add_version(db, episode_id, data.text_md, "human")
    await db.commit()
    await db.refresh(v)
    return v


@router.get("/script-versions/{version_id}", response_model=ScriptVersionOut)
async def get_version(version_id: int, db: AsyncSession = Depends(get_session)):
    v = await db.get(ScriptVersion, version_id)
    if not v:
        raise HTTPException(404, "Версію не знайдено")
    return v


@router.get("/episodes/{episode_id}/script/diff", response_model=ScriptDiffOut)
async def diff_versions(episode_id: int, a: int, b: int, db: AsyncSession = Depends(get_session)):
    """FR-002-03: unified diff між двома версіями."""
    va, vb = await db.get(ScriptVersion, a), await db.get(ScriptVersion, b)
    if not va or not vb or {va.episode_id, vb.episode_id} != {episode_id}:
        raise HTTPException(404, "Версію не знайдено")
    diff = difflib.unified_diff(va.text_md.splitlines(), vb.text_md.splitlines(),
                                fromfile=f"v{a}", tofile=f"v{b}", lineterm="")
    return ScriptDiffOut(a=a, b=b, diff="\n".join(diff))


@router.post("/episodes/{episode_id}/script/generate", response_model=JobOut, status_code=202)
async def generate_script(episode_id: int, data: IdeaIn, db: AsyncSession = Depends(get_session),
                          runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """US-002-01: ідея → чернетка (довга операція → Job)."""
    await _episode(db, episode_id)
    await require_stage(db, episode_id, pl.Stage.SCRIPT)
    return await start_job(db, runner, "script.generate", episode_id, {"idea": data.idea})


@router.post("/script-versions/{version_id}/age-check", response_model=JobOut, status_code=202)
async def check_age(version_id: int, db: AsyncSession = Depends(get_session),
                    runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """FR-002-06."""
    v = await db.get(ScriptVersion, version_id)
    if not v:
        raise HTTPException(404, "Версію не знайдено")
    return await start_job(db, runner, "script.age_check", v.episode_id,
                           {"script_version_id": v.id})


# --- Таблиця шотів ------------------------------------------------------------------

def _shot_out(s: Shot) -> ShotOut:
    out = ShotOut.model_validate(s)
    out.character_ids = [c.id for c in s.characters]
    return out


@router.post("/episodes/{episode_id}/shots/generate", response_model=JobOut, status_code=202)
async def generate_shots(episode_id: int, data: ShotlistGenerateIn | None = None,
                         db: AsyncSession = Depends(get_session),
                         runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """US-002-03: «Розбити на шоти». Потребує затвердженого сценарію."""
    await _episode(db, episode_id)
    await require_stage(db, episode_id, pl.Stage.SHOTLIST)
    payload = {"script_version_id": data.script_version_id} if data else {}
    return await start_job(db, runner, "shotlist.generate", episode_id, payload)


@router.get("/episodes/{episode_id}/shots", response_model=ShotTableOut)
async def get_shots(episode_id: int, db: AsyncSession = Depends(get_session)):
    """US-002-04: таблиця + хронометраж + попередня вартість."""
    await _episode(db, episode_id)
    shots = await service.episode_shots(db, episode_id)
    scenes = (await db.scalars(select(Scene).where(Scene.episode_id == episode_id)
                               .order_by(Scene.number))).all()
    return ShotTableOut(scenes=[SceneOut.model_validate(s) for s in scenes],
                        shots=[_shot_out(s) for s in shots],
                        estimate=service.shots_estimate(shots))


async def _apply_fields(db: AsyncSession, shot: Shot, data: ShotFields, series_id: int) -> None:
    fields = data.model_dump(exclude_unset=True, exclude={"character_ids"})
    for k, v in fields.items():
        if v is not None:
            setattr(shot, k, v)
    if data.character_ids is not None:
        try:
            shot.characters = await service.characters_by_ids(db, series_id, data.character_ids)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e


async def _load_shot(db: AsyncSession, shot_id: int) -> tuple[Shot, Episode]:
    shot = (await db.scalars(select(Shot).where(Shot.id == shot_id)
                             .options(selectinload(Shot.characters)))).first()
    if not shot:
        raise HTTPException(404, "Шот не знайдено")
    return shot, await db.get(Episode, shot.episode_id)


@router.post("/scenes/{scene_id}/shots", response_model=ShotOut, status_code=201)
async def create_shot(scene_id: int, data: ShotFields, db: AsyncSession = Depends(get_session)):
    scene = await db.get(Scene, scene_id)
    if not scene:
        raise HTTPException(404, "Сцену не знайдено")
    ep = await db.get(Episode, scene.episode_id)
    fields = {k: v for k, v in data.model_dump(exclude={"character_ids"}).items()
              if v is not None}
    try:
        chars = await service.characters_by_ids(db, ep.series_id, data.character_ids or [])
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    shot = await service.add_shot(db, scene, characters=chars, **fields)
    await db.commit()
    shot, _ = await _load_shot(db, shot.id)
    return _shot_out(shot)


@router.patch("/shots/{shot_id}", response_model=ShotOut)
async def patch_shot(shot_id: int, data: ShotFields, db: AsyncSession = Depends(get_session)):
    """Код шоту не редагується (FR-002-04) — його немає серед полів."""
    shot, ep = await _load_shot(db, shot_id)
    await _apply_fields(db, shot, data, ep.series_id)
    await touch_stage(db, ep.id, pl.Stage.SHOTLIST)
    await db.commit()
    shot, _ = await _load_shot(db, shot_id)
    return _shot_out(shot)


@router.delete("/shots/{shot_id}", status_code=204)
async def delete_shot(shot_id: int, db: AsyncSession = Depends(get_session)):
    shot = (await db.scalars(select(Shot).where(Shot.id == shot_id)
                             .options(selectinload(Shot.characters)))).first()
    if shot:
        episode_id = shot.episode_id
        await db.delete(shot)
        await touch_stage(db, episode_id, pl.Stage.SHOTLIST)
        await db.commit()


@router.post("/episodes/{episode_id}/shots/reorder", response_model=list[ShotOut])
async def reorder_shots(episode_id: int, data: ReorderIn, db: AsyncSession = Depends(get_session)):
    await _episode(db, episode_id)
    try:
        await service.reorder(db, episode_id, data.shot_ids)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    await db.commit()
    return [_shot_out(s) for s in await service.episode_shots(db, episode_id)]


# --- Задачі ----------------------------------------------------------------------

@router.get("/jobs/{job_id}", response_model=JobOut, tags=["jobs"])
async def get_job(job_id: int, db: AsyncSession = Depends(get_session)):
    job = await db.get(Job, job_id)
    if not job:
        raise HTTPException(404, "Задачу не знайдено")
    return job
