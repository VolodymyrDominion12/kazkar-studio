"""Spec 008: REST Shorts — пропозиції, кроп, субтитри/плашка, рендер, улюблені шоти."""

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import jobs, storage
from app.api.script import require_stage, start_job
from app.api.series import touch_stage
from app.db import get_session
from app.models import Asset, Episode, Series, Short, Shot
from app.pipeline import stages as pl
from app.schemas import FavoriteIn, JobOut, ShortIn, ShortOut, ShortPatch, ShortsOut
from app.shorts import render as sr
from app.shorts import service
from app.storyboard.service import latest_render

router = APIRouter(prefix="/api/v1", tags=["shorts"])


async def _episode(db: AsyncSession, episode_id: int) -> Episode:
    ep = await db.get(Episode, episode_id)
    if not ep:
        raise HTTPException(404, "Серію не знайдено")
    return ep


async def _short(db: AsyncSession, short_id: int) -> Short:
    s = await db.get(Short, short_id)
    if not s:
        raise HTTPException(404, "Short не знайдено")
    return s


async def short_out(db: AsyncSession, s: Short) -> ShortOut:
    return ShortOut(
        id=s.id, episode_id=s.episode_id, title=s.title, start_s=s.start_s, end_s=s.end_s,
        duration_s=round(s.end_s - s.start_s, 3), crop=s.crop or [], subtitles=s.subtitles,
        endcard_text=s.endcard_text, endcard_s=s.endcard_s,
        related_episode_id=s.related_episode_id, related_video=s.related_video,
        source=s.source, score=s.score, reason=s.reason, asset_id=s.asset_id,
        status=await service.short_status(db, s), rendered=s.rendered or {})


async def shorts_out(db: AsyncSession, ep: Episode) -> ShortsOut:
    rows = (await db.scalars(select(Short).where(Short.episode_id == ep.id)
                             .order_by(Short.source != "whole", -Short.score, Short.id))).all()
    final = await latest_render(db, ep.id, "final")
    series = await db.get(Series, ep.series_id)
    min_s, max_s = service.limits()
    problem = await service.shorts_problem(db, ep)
    return ShortsOut(shorts=[await short_out(db, s) for s in rows],
                     final_render_id=final.id if final else None,
                     final_asset_id=final.asset_id if final else None,
                     final_duration_s=final.duration_s if final else 0.0,
                     final_aspect=ep.aspect, min_s=min_s, max_s=max_s,
                     series_format=series.format, can_approve=problem is None, problem=problem)


async def _final_or_409(db: AsyncSession, ep: Episode):
    try:
        return await service.final_source(db, ep)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e


@router.get("/episodes/{episode_id}/shorts", response_model=ShortsOut)
async def list_shorts(episode_id: int, db: AsyncSession = Depends(get_session)):
    return await shorts_out(db, await _episode(db, episode_id))


@router.post("/episodes/{episode_id}/shorts/suggest", response_model=ShortsOut)
async def suggest_shorts(episode_id: int, db: AsyncSession = Depends(get_session)):
    """US-008-01: 3–5 фрагментів 15–60 с (репліки, динаміка, ⭐ улюблені шоти)."""
    ep = await _episode(db, episode_id)
    await require_stage(db, episode_id, pl.Stage.SHORTS)
    await _final_or_409(db, ep)
    series = await db.get(Series, ep.series_id)
    if series.format == "shorts":
        await service.whole_episode_short(db, ep)
    else:
        created = await service.suggest_for(db, ep)
        if not created:
            min_s, _ = service.limits()
            raise HTTPException(409, f"Серія закоротка: немає фрагментів від {min_s:.0f} с "
                                     "із цілих кліпів — додайте фрагмент вручну")
    await touch_stage(db, ep.id, pl.Stage.SHORTS)
    await db.commit()
    return await shorts_out(db, ep)


@router.post("/episodes/{episode_id}/shorts", response_model=ShortOut, status_code=201)
async def create_short(episode_id: int, data: ShortIn, db: AsyncSession = Depends(get_session)):
    ep = await _episode(db, episode_id)
    await require_stage(db, episode_id, pl.Stage.SHORTS)
    final = await _final_or_409(db, ep)
    problem = service.window_problem(data.start_s, data.end_s, final.duration_s)
    if problem:
        raise HTTPException(422, problem)
    series = await db.get(Series, ep.series_id)
    shorts_only = series.format == "shorts"
    s = Short(episode_id=ep.id, title=data.title or f"Фрагмент {data.start_s:.0f}–"
              f"{data.end_s:.0f} с", start_s=round(data.start_s, 3), end_s=round(data.end_s, 3),
              crop=[{"t": 0.0, "x": 0.5}], subtitles=True,
              endcard_text="" if shorts_only else service.DEFAULT_ENDCARD, endcard_s=3.0,
              related_episode_id=None if shorts_only else ep.id, related_video="",
              source="manual", rendered={})
    db.add(s)
    await touch_stage(db, ep.id, pl.Stage.SHORTS)
    await db.commit()
    return await short_out(db, s)


@router.patch("/shorts/{short_id}", response_model=ShortOut)
async def patch_short(short_id: int, data: ShortPatch, db: AsyncSession = Depends(get_session)):
    """US-008-02 / FR-008-01..03: вікно, ключі кропу, субтитри, плашка, relatedVideo."""
    s = await _short(db, short_id)
    ep = await db.get(Episode, s.episode_id)
    upd = data.model_dump(exclude_unset=True)
    start, end = upd.get("start_s", s.start_s), upd.get("end_s", s.end_s)
    if "start_s" in upd or "end_s" in upd:
        final = await _final_or_409(db, ep)
        problem = service.window_problem(start, end, final.duration_s)
        if problem:
            raise HTTPException(422, problem)
    if "crop" in upd:
        upd["crop"] = sr.normalize_keys(upd["crop"], end - start)
    for k, v in upd.items():
        setattr(s, k, round(v, 3) if k in ("start_s", "end_s") else v)
    if upd.keys() - {"related_video", "title"}:  # назва і посилання не змінюють відео
        await touch_stage(db, ep.id, pl.Stage.SHORTS)
    await db.commit()
    return await short_out(db, s)


@router.delete("/shorts/{short_id}", status_code=204)
async def delete_short(short_id: int, db: AsyncSession = Depends(get_session)):
    s = await _short(db, short_id)
    episode_id = s.episode_id
    await db.delete(s)
    await touch_stage(db, episode_id, pl.Stage.SHORTS)
    await db.commit()


@router.get("/shorts/{short_id}/preview.jpg")
async def preview(short_id: int, t: float = Query(0.0, ge=0),
                  db: AsyncSession = Depends(get_session)):
    """Кадр 540×960 у момент t (від початку Short) з безпечними зонами — для ключів кропу."""
    import asyncio

    s = await _short(db, short_id)
    final = await _final_or_409(db, await db.get(Episode, s.episode_id))
    t = min(t, max(s.end_s - s.start_s - 0.05, 0))
    keys = sr.normalize_keys(s.crop, s.end_s - s.start_s)
    data = await storage.aget((await db.get(Asset, final.asset_id)).s3_key)
    jpg = await asyncio.to_thread(sr.preview_frame, data, s.start_s + t, sr.x_at(keys, t))
    return Response(jpg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/shorts/{short_id}/render", response_model=JobOut, status_code=202)
async def render(short_id: int, db: AsyncSession = Depends(get_session),
                 runner: jobs.JobRunner = Depends(jobs.get_runner)):
    s = await _short(db, short_id)
    await require_stage(db, s.episode_id, pl.Stage.SHORTS)
    await _final_or_409(db, await db.get(Episode, s.episode_id))
    return await start_job(db, runner, "shorts.render", s.episode_id, {"short_id": s.id})


@router.get("/shorts/{short_id}/file")
async def short_file(short_id: int, db: AsyncSession = Depends(get_session)):
    s = await _short(db, short_id)
    if s.asset_id is None:
        raise HTTPException(404, "Short ще не відрендерено")
    asset = await db.get(Asset, s.asset_id)
    ep = await db.get(Episode, s.episode_id)
    return Response(await storage.aget(asset.s3_key), media_type="video/mp4",
                    headers={"Content-Disposition":
                             f'inline; filename="kazkar_E{ep.number:02d}_short{s.id}.mp4"'})


@router.put("/shots/{shot_id}/favorite")
async def favorite(shot_id: int, data: FavoriteIn, db: AsyncSession = Depends(get_session)):
    """US-008-01: позначка «улюблене» — підказка для пропозицій (етапи не змінюються)."""
    shot = await db.get(Shot, shot_id)
    if not shot:
        raise HTTPException(404, "Шот не знайдено")
    shot.favorite = data.favorite
    await db.commit()
    return {"shot_id": shot.id, "favorite": shot.favorite}
