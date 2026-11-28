"""Spec 005: REST сторіборду й аніматика."""

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import jobs, storage
from app.api.script import require_stage, start_job
from app.db import get_session
from app.models import Asset, Episode, Frame, Provenance, Render, Shot
from app.pipeline import stages as pl
from app.schemas import (
    AnimaticStatusOut,
    EditIn,
    FrameOut,
    FramesIn,
    JobOut,
    RenderIn,
    RenderOut,
)
from app.storyboard import service

router = APIRouter(prefix="/api/v1", tags=["storyboard"])
MAX_MUSIC_BYTES = 50 * 1024 * 1024
MUSIC_MIME = {".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4",
              ".ogg": "audio/ogg", ".flac": "audio/flac"}


async def _episode(db: AsyncSession, episode_id: int) -> Episode:
    ep = await db.get(Episode, episode_id)
    if not ep:
        raise HTTPException(404, "Серію не знайдено")
    return ep


async def frames_out(db: AsyncSession, frames: list[Frame]) -> list[FrameOut]:
    prov = {p.asset_id: p for p in (await db.scalars(select(Provenance).where(
        Provenance.asset_id.in_([f.asset_id for f in frames])))).all()} if frames else {}
    return [FrameOut(id=f.id, shot_id=f.shot_id, variant=f.variant, selected=f.selected,
                     edit_of=f.edit_of, instruction=f.instruction,
                     provider=prov[f.asset_id].provider if f.asset_id in prov else "",
                     commercial_ok=prov[f.asset_id].commercial_ok if f.asset_id in prov else False)
            for f in frames]


def render_out(r: Render) -> RenderOut:
    return RenderOut(id=r.id, kind=r.kind, duration_s=r.duration_s, created_at=r.created_at,
                     warnings=r.settings.get("warnings", []),
                     final_ready=r.settings.get("final_ready", []))


# --- Кадри -------------------------------------------------------------------------

@router.post("/episodes/{episode_id}/storyboard/frames", response_model=JobOut, status_code=202)
async def generate_frames(episode_id: int, data: FramesIn | None = None,
                          db: AsyncSession = Depends(get_session),
                          runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """US-005-01."""
    await _episode(db, episode_id)
    await require_stage(db, episode_id, pl.Stage.STORYBOARD)
    data = data or FramesIn()
    return await start_job(db, runner, "storyboard.frames", episode_id,
                           {"shot_ids": data.shot_ids, "variants": data.variants})


@router.get("/episodes/{episode_id}/frames", response_model=list[FrameOut])
async def list_frames(episode_id: int, db: AsyncSession = Depends(get_session)):
    await _episode(db, episode_id)
    q = (select(Frame).join(Shot, Frame.shot_id == Shot.id)
         .where(Shot.episode_id == episode_id).order_by(Shot.order, Frame.variant))
    return await frames_out(db, list((await db.scalars(q)).all()))


async def _frame(db: AsyncSession, frame_id: int) -> tuple[Frame, Shot]:
    f = await db.get(Frame, frame_id)
    if not f:
        raise HTTPException(404, "Кадр не знайдено")
    return f, await db.get(Shot, f.shot_id)


@router.post("/frames/{frame_id}/select", response_model=FrameOut)
async def select_frame(frame_id: int, db: AsyncSession = Depends(get_session)):
    """US-005-02: обрати кадр."""
    f, _ = await _frame(db, frame_id)
    await service.select_frame(db, f)
    await db.commit()
    return (await frames_out(db, [f]))[0]


@router.post("/frames/{frame_id}/edit", response_model=JobOut, status_code=202)
async def edit_frame(frame_id: int, data: EditIn, db: AsyncSession = Depends(get_session),
                     runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """US-005-02: точкова правка."""
    f, shot = await _frame(db, frame_id)
    await require_stage(db, shot.episode_id, pl.Stage.STORYBOARD)
    return await start_job(db, runner, "storyboard.edit", shot.episode_id,
                           {"frame_id": f.id, "instruction": data.instruction.strip()})


@router.get("/frames/{frame_id}/file")
async def frame_file(frame_id: int, db: AsyncSession = Depends(get_session)):
    f, _ = await _frame(db, frame_id)
    asset = await db.get(Asset, f.asset_id)
    return Response(content=await storage.aget(asset.s3_key), media_type=asset.mime,
                    headers={"Cache-Control": "private, max-age=86400"})


# --- Аніматик -------------------------------------------------------------------------

@router.post("/episodes/{episode_id}/music", status_code=201)
async def upload_music(episode_id: int, file: UploadFile = File(...),
                       db: AsyncSession = Depends(get_session)) -> dict:
    """Чорнова музика для аніматика (генерація музики — spec 007)."""
    await _episode(db, episode_id)
    name = file.filename or ""
    ext = name[name.rfind("."):].lower() if "." in name else ""
    if ext not in MUSIC_MIME:
        raise HTTPException(415, "Підтримуються: " + ", ".join(MUSIC_MIME))
    data = await file.read(MAX_MUSIC_BYTES + 1)
    if not data or len(data) > MAX_MUSIC_BYTES:
        raise HTTPException(413, "Файл порожній або більший за 50 МБ")
    asset = await service.save_music(db, episode_id, data, MUSIC_MIME[ext], name)
    await db.commit()
    return {"asset_id": asset.id, "filename": name}


@router.post("/episodes/{episode_id}/animatic/render", response_model=JobOut, status_code=202)
async def render_animatic(episode_id: int, data: RenderIn | None = None,
                          db: AsyncSession = Depends(get_session),
                          runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """US-005-03: зібрати аніматик. Потребує затвердженого сторіборду."""
    await _episode(db, episode_id)
    await require_stage(db, episode_id, pl.Stage.ANIMATIC)
    music_id = data.music_asset_id if data else None
    if music_id is None:
        latest = await service.latest_music(db, episode_id)
        music_id = latest.id if latest else None
    return await start_job(db, runner, "animatic.render", episode_id,
                           {"music_asset_id": music_id})


@router.get("/episodes/{episode_id}/renders", response_model=list[RenderOut])
async def list_renders(episode_id: int, db: AsyncSession = Depends(get_session)):
    await _episode(db, episode_id)
    q = select(Render).where(Render.episode_id == episode_id).order_by(Render.id.desc())
    return [render_out(r) for r in (await db.scalars(q)).all()]


@router.get("/episodes/{episode_id}/animatic/status", response_model=AnimaticStatusOut)
async def animatic_status(episode_id: int, db: AsyncSession = Depends(get_session)):
    """FR-005-04: чи можна затвердити аніматик зараз."""
    await _episode(db, episode_id)
    problem = await service.animatic_problem(db, episode_id)
    r = await service.latest_render(db, episode_id)
    return AnimaticStatusOut(can_approve=problem is None, problem=problem,
                             render=render_out(r) if r else None)


@router.get("/renders/{render_id}/file")
async def render_file(render_id: int, db: AsyncSession = Depends(get_session)):
    r = await db.get(Render, render_id)
    if not r or r.asset_id is None:
        raise HTTPException(404, "Рендер не знайдено")
    asset = await db.get(Asset, r.asset_id)
    ep = await db.get(Episode, r.episode_id)
    return Response(content=await storage.aget(asset.s3_key), media_type="video/mp4",
                    headers={"Content-Disposition":
                             f'inline; filename="episode_{ep.number:02d}_{r.kind}_{r.id}.mp4"'})
