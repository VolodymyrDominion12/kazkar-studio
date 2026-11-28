"""Spec 003: REST озвучки — каст, репліки, синтез, власні записи, дублі, субтитри."""

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import jobs, storage
from app.api.script import require_stage, start_job
from app.api.series import touch_stage
from app.db import get_session
from app.models import Asset, AudioClip, Character, Episode, Line, Provenance, Shot, VoiceCast
from app.pipeline import stages as pl
from app.providers import registry
from app.schemas import (
    ClipOut,
    JobOut,
    LineIn,
    LineOut,
    LinePatch,
    NormalizeIn,
    NormalizeOut,
    SynthesizeIn,
    VoiceCastIn,
    VoiceCastOut,
)
from app.voice import service
from app.voice.text import normalize

router = APIRouter(prefix="/api/v1", tags=["voice"])

UPLOAD_EXT = {".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".webm", ".flac", ".mp4"}
MAX_UPLOAD_BYTES = 50 * 1024 * 1024


# --- Каст ---------------------------------------------------------------------------------

@router.get("/voice/providers", response_model=list[str])
async def voice_providers():
    """Доступні TTS (з ключем) + «мій запис»."""
    return [*registry.available("tts"), service.UPLOAD]


@router.get("/series/{series_id}/voice-casts", response_model=list[VoiceCastOut])
async def list_casts(series_id: int, db: AsyncSession = Depends(get_session)):
    chars = (await db.scalars(select(Character).where(Character.series_id == series_id)
                              .order_by(Character.id))).all()
    casts = {c.character_id: c for c in (await db.scalars(select(VoiceCast).where(
        VoiceCast.character_id.in_([c.id for c in chars])))).all()} if chars else {}
    return [
        VoiceCastOut(character_id=c.id, character_name=c.name,
                     provider=casts[c.id].provider if c.id in casts else None,
                     voice_id=casts[c.id].voice_id if c.id in casts else "",
                     settings=casts[c.id].settings if c.id in casts else {})
        for c in chars
    ]


@router.put("/characters/{character_id}/voice-cast", response_model=VoiceCastOut)
async def set_cast(character_id: int, data: VoiceCastIn, db: AsyncSession = Depends(get_session)):
    """US-003-01."""
    char = await db.get(Character, character_id)
    if not char:
        raise HTTPException(404, "Персонажа не знайдено")
    cast = await service.cast_for(db, character_id)
    if cast is None:
        cast = VoiceCast(character_id=character_id)
        db.add(cast)
    cast.provider, cast.voice_id, cast.settings = data.provider, data.voice_id, data.settings
    await db.commit()
    return VoiceCastOut(character_id=char.id, character_name=char.name, provider=cast.provider,
                        voice_id=cast.voice_id, settings=cast.settings)


# --- Репліки ----------------------------------------------------------------------------

async def _lines_out(db: AsyncSession, lines: list[Line]) -> list[LineOut]:
    shot_ids = {ln.shot_id for ln in lines}
    codes = dict((await db.execute(select(Shot.id, Shot.code)
                                   .where(Shot.id.in_(shot_ids)))).all()) if shot_ids else {}
    asset_ids = [c.asset_id for ln in lines for c in ln.clips]
    prov = {p.asset_id: p for p in (await db.scalars(select(Provenance).where(
        Provenance.asset_id.in_(asset_ids)))).all()} if asset_ids else {}
    return [
        LineOut(
            id=ln.id, shot_id=ln.shot_id, shot_code=codes.get(ln.shot_id, ""),
            character_id=ln.character_id, text=ln.text, emotion=ln.emotion, order=ln.order,
            duration_s=ln.duration_s,
            clips=[ClipOut(id=c.id, take=c.take, selected=c.selected, duration_s=c.duration_s,
                           provider=prov[c.asset_id].provider if c.asset_id in prov else "",
                           commercial_ok=prov[c.asset_id].commercial_ok
                           if c.asset_id in prov else False)
                   for c in ln.clips],
        )
        for ln in lines
    ]


async def _one_line_out(db: AsyncSession, episode_id: int, line_id: int) -> LineOut:
    lines = [ln for ln in await service.episode_lines(db, episode_id) if ln.id == line_id]
    return (await _lines_out(db, lines))[0]


async def _line(db: AsyncSession, line_id: int) -> tuple[Line, Shot]:
    line = await db.get(Line, line_id)
    if not line:
        raise HTTPException(404, "Репліку не знайдено")
    return line, await db.get(Shot, line.shot_id)


async def _check_character(db: AsyncSession, character_id: int | None, series_id: int) -> None:
    if character_id is None:
        return
    c = await db.get(Character, character_id)
    if not c or c.series_id != series_id:
        raise HTTPException(422, "Персонаж не належить цьому серіалу")


@router.get("/episodes/{episode_id}/lines", response_model=list[LineOut])
async def list_lines(episode_id: int, db: AsyncSession = Depends(get_session)):
    return await _lines_out(db, await service.episode_lines(db, episode_id))


@router.post("/episodes/{episode_id}/lines/sync")
async def sync_lines(episode_id: int, db: AsyncSession = Depends(get_session)) -> dict:
    """Підтягнути репліки з колонки «Репліка» таблиці шотів."""
    ep = await db.get(Episode, episode_id)
    if not ep:
        raise HTTPException(404, "Серію не знайдено")
    created = await service.sync_lines(db, ep)
    await db.commit()
    return {"created": created}


@router.post("/shots/{shot_id}/lines", response_model=LineOut, status_code=201)
async def create_line(shot_id: int, data: LineIn, db: AsyncSession = Depends(get_session)):
    shot = await db.get(Shot, shot_id)
    if not shot:
        raise HTTPException(404, "Шот не знайдено")
    ep = await db.get(Episode, shot.episode_id)
    await _check_character(db, data.character_id, ep.series_id)
    n = len((await db.scalars(select(Line.id).where(Line.shot_id == shot_id))).all())
    line = Line(shot_id=shot_id, order=n, **data.model_dump())
    db.add(line)
    await touch_stage(db, ep.id, pl.Stage.VOICE)
    await db.commit()
    return await _one_line_out(db, ep.id, line.id)


@router.patch("/lines/{line_id}", response_model=LineOut)
async def patch_line(line_id: int, data: LinePatch, db: AsyncSession = Depends(get_session)):
    line, shot = await _line(db, line_id)
    fields = data.model_dump(exclude_unset=True)
    if "character_id" in fields:
        ep = await db.get(Episode, shot.episode_id)
        await _check_character(db, fields["character_id"], ep.series_id)
    for k, v in fields.items():
        if v is not None or k == "character_id":
            setattr(line, k, v)
    await touch_stage(db, shot.episode_id, pl.Stage.VOICE)
    await db.commit()
    return await _one_line_out(db, shot.episode_id, line_id)


@router.delete("/lines/{line_id}", status_code=204)
async def delete_line(line_id: int, db: AsyncSession = Depends(get_session)):
    line = await db.get(Line, line_id)
    if line:
        shot = await db.get(Shot, line.shot_id)
        # SQL-видалення: без лінивого завантаження колекції clips (async)
        await db.execute(delete(AudioClip).where(AudioClip.line_id == line_id))
        await db.execute(delete(Line).where(Line.id == line_id))
        db.expunge(line)
        await db.flush()
        await service.recompute_shot_duration(db, shot.id)
        await touch_stage(db, shot.episode_id, pl.Stage.VOICE)
        await db.commit()


@router.post("/voice/normalize", response_model=NormalizeOut)
async def normalize_preview(data: NormalizeIn):
    """FR-003-01: як текст піде в TTS."""
    n = normalize(data.text, data.emotion)
    return NormalizeOut(text=n.text, warnings=n.warnings)


# --- Синтез і записи ----------------------------------------------------------------------

@router.post("/episodes/{episode_id}/voice/synthesize", response_model=JobOut, status_code=202)
async def synthesize_episode(episode_id: int, data: SynthesizeIn | None = None,
                             db: AsyncSession = Depends(get_session),
                             runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """US-003-02: озвучити всю серію."""
    if not await db.get(Episode, episode_id):
        raise HTTPException(404, "Серію не знайдено")
    await require_stage(db, episode_id, pl.Stage.VOICE)
    return await start_job(db, runner, "voice.synthesize_episode", episode_id,
                           {"only_missing": bool(data and data.only_missing)})


@router.post("/lines/{line_id}/synthesize", response_model=JobOut, status_code=202)
async def synthesize_line(line_id: int, db: AsyncSession = Depends(get_session),
                          runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """US-003-02: перегенерувати одну репліку."""
    _, shot = await _line(db, line_id)
    await require_stage(db, shot.episode_id, pl.Stage.VOICE)
    return await start_job(db, runner, "voice.synthesize_line", shot.episode_id,
                           {"line_id": line_id})


@router.post("/lines/{line_id}/upload", response_model=JobOut, status_code=202)
async def upload_recording(line_id: int, file: UploadFile = File(...),
                           db: AsyncSession = Depends(get_session),
                           runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """US-003-03: власний запис (WAV/MP3/M4A зі смартфона)."""
    _, shot = await _line(db, line_id)
    await require_stage(db, shot.episode_id, pl.Stage.VOICE)
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in UPLOAD_EXT:
        raise HTTPException(415, "Підтримуються: " + ", ".join(sorted(UPLOAD_EXT)))
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Файл завеликий (максимум 50 МБ)")
    if not data:
        raise HTTPException(422, "Порожній файл")
    raw_key = f"uploads/raw/{uuid.uuid4().hex}{suffix}"
    await storage.aput(raw_key, data, file.content_type or "application/octet-stream")
    return await start_job(db, runner, "voice.process_upload", shot.episode_id,
                           {"line_id": line_id, "raw_key": raw_key, "suffix": suffix,
                            "filename": file.filename or ""})


@router.post("/audio-clips/{clip_id}/select", response_model=list[LineOut])
async def select_clip(clip_id: int, db: AsyncSession = Depends(get_session)):
    clip = await db.get(AudioClip, clip_id)
    if not clip:
        raise HTTPException(404, "Дубль не знайдено")
    await service.select_take(db, clip)
    await db.commit()
    _, shot = await _line(db, clip.line_id)
    return [await _one_line_out(db, shot.episode_id, clip.line_id)]


@router.get("/audio-clips/{clip_id}/file")
async def clip_file(clip_id: int, db: AsyncSession = Depends(get_session)):
    clip = await db.get(AudioClip, clip_id)
    if not clip:
        raise HTTPException(404, "Дубль не знайдено")
    asset = await db.get(Asset, clip.asset_id)
    data = await storage.aget(asset.s3_key)
    return Response(content=data, media_type=asset.mime,
                    headers={"Cache-Control": "private, max-age=3600"})


@router.get("/episodes/{episode_id}/subtitles.srt", response_class=PlainTextResponse)
async def subtitles(episode_id: int, db: AsyncSession = Depends(get_session)):
    """FR-003-05."""
    ep = await db.get(Episode, episode_id)
    if not ep:
        raise HTTPException(404, "Серію не знайдено")
    return PlainTextResponse(
        await service.episode_srt(db, episode_id), media_type="application/x-subrip",
        headers={"Content-Disposition": f'attachment; filename="episode_{ep.number:02d}.srt"'},
    )
