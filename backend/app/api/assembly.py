"""Spec 007: REST монтажу — таймлайн, музика/фолі, постобробка, фінальний рендер, експорт, шаблони."""

import json

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app import jobs, storage
from app.api.script import require_stage, start_job
from app.api.storyboard import MUSIC_MIME, render_out
from app.assembly import service
from app.assembly import timeline as tl
from app.db import get_session
from app.models import Asset, Episode, Render, Series, SeriesTemplate, Shot
from app.pipeline import stages as pl
from app.providers import registry
from app.schemas import (
    ClipTrimIn,
    FinalStatusOut,
    JobOut,
    MoveIn,
    MusicGenerateIn,
    MusicIn,
    PostIn,
    RenderSettingsIn,
    SfxGenerateIn,
    TemplateOut,
    TimelineClipOut,
    TimelineOut,
    VolumeIn,
)
from app.storyboard.service import latest_render

router = APIRouter(prefix="/api/v1", tags=["assembly"])
MAX_UPLOAD = 500 * 1024 * 1024
TEMPLATE_MIME = {
    "intro": {".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"},
    "endcard": {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".webp": "image/webp"},
    "lut": {".cube": "text/plain"},
}
TEMPLATE_MIME["outro"] = TEMPLATE_MIME["intro"]


async def _episode(db: AsyncSession, episode_id: int) -> Episode:
    ep = await db.get(Episode, episode_id)
    if not ep:
        raise HTTPException(404, "Серію не знайдено")
    return ep


async def _shot(db: AsyncSession, ep: Episode, shot_id: int) -> Shot:
    shot = await db.get(Shot, shot_id)
    if not shot or shot.episode_id != ep.id:
        raise HTTPException(404, "Шот не знайдено")
    return shot


def timeline_out(state: dict, r: tl.Resolved) -> TimelineOut:
    trims = {c["shot_id"]: c for c in state["clips"]}
    clips = []
    for v in r.video:
        c = trims.get(v.shot_id, {})
        clips.append(TimelineClipOut(
            shot_id=v.shot_id, code=v.name.split(" ")[0] if v.shot_id else v.kind,
            kind=v.kind, take_id=v.take_id, asset_id=v.asset_id, start_s=round(v.start, 3),
            duration_s=round(v.duration, 3), in_s=c.get("in_s", v.source_in),
            out_s=c.get("out_s", v.source_in + v.duration), media_duration_s=v.media_duration,
            name=v.name, sfx=(state.get("sfx") or {}).get(str(v.shot_id)) if v.shot_id else None))
    audio = [{"role": a.role, "asset_id": a.asset_id, "start_s": round(a.start, 3),
              "duration_s": round(a.duration, 3), "volume": a.volume, "name": a.name}
             for a in r.audio]
    return TimelineOut(duration_s=round(r.duration, 3), body_start_s=r.body_start,
                       body_end_s=r.body_end, clips=clips, audio=audio,
                       subtitles=len(r.subtitles), warnings=r.warnings,
                       music=state.get("music"), render=state.get("render") or {})


async def _edit(db: AsyncSession, ep: Episode, fn) -> TimelineOut:
    """Спільне для всіх правок: свіжий стан → зміна → збереження (+ OTIO, + touch етапу)."""
    _, state, _ = await service.current(db, ep)
    try:
        fn(state)
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    r = await service.save_state(db, ep, state)
    _, state, r = await service.current(db, ep)
    await db.commit()
    return timeline_out(state, r)


# --- Таймлайн (US-007-01, FR-007-01) --------------------------------------------------------

@router.get("/episodes/{episode_id}/timeline", response_model=TimelineOut)
async def get_timeline(episode_id: int, db: AsyncSession = Depends(get_session)):
    ep = await _episode(db, episode_id)
    _, state, r = await service.current(db, ep)
    await db.commit()
    return timeline_out(state, r)


@router.get("/episodes/{episode_id}/timeline.otio")
async def timeline_otio(episode_id: int, db: AsyncSession = Depends(get_session)):
    """FR-007-01: документ OpenTimelineIO (медіа — посилання kazkar://assets/{id})."""
    ep = await _episode(db, episode_id)
    row, _, _ = await service.current(db, ep)
    await db.commit()
    return Response(json.dumps(row.otio, ensure_ascii=False, indent=2),
                    media_type="application/json",
                    headers={"Content-Disposition":
                             f'attachment; filename="episode_{ep.number:02d}.otio"'})


@router.get("/episodes/{episode_id}/subtitles.srt")
async def subtitles(episode_id: int, db: AsyncSession = Depends(get_session)):
    ep = await _episode(db, episode_id)
    _, _, r = await service.current(db, ep)
    await db.commit()
    return Response(tl.to_srt(r), media_type="application/x-subrip; charset=utf-8")


@router.patch("/episodes/{episode_id}/timeline/clips/{shot_id}", response_model=TimelineOut)
async def trim_clip(episode_id: int, shot_id: int, data: ClipTrimIn,
                    db: AsyncSession = Depends(get_session)):
    """US-007-01: обрізати початок/кінець кліпу (у секундах дубля)."""
    ep = await _episode(db, episode_id)
    if data.out_s is not None and data.out_s <= data.in_s:
        raise HTTPException(422, "Кінець має бути пізніше за початок")

    def apply(state):
        c = service.find_clip(state, shot_id)
        c["in_s"], c["out_s"] = data.in_s, data.out_s
    return await _edit(db, ep, apply)


@router.post("/episodes/{episode_id}/timeline/clips/{shot_id}/move", response_model=TimelineOut)
async def move_clip(episode_id: int, shot_id: int, data: MoveIn,
                    db: AsyncSession = Depends(get_session)):
    """US-007-01: поміняти кліп місцями із сусіднім."""
    ep = await _episode(db, episode_id)
    return await _edit(db, ep, lambda st: service.move_clip(st, shot_id, data.direction))


@router.post("/episodes/{episode_id}/timeline/reset", response_model=TimelineOut)
async def reset_timeline(episode_id: int, db: AsyncSession = Depends(get_session)):
    """Порядок шотів і обрізання за замовчуванням (музика й SFX лишаються)."""
    ep = await _episode(db, episode_id)
    return await _edit(db, ep, lambda st: st.update(clips=[]))


@router.put("/episodes/{episode_id}/timeline/render", response_model=TimelineOut)
async def render_settings(episode_id: int, data: RenderSettingsIn,
                          db: AsyncSession = Depends(get_session)):
    ep = await _episode(db, episode_id)
    return await _edit(db, ep, lambda st: st.update(render=data.model_dump()))


# --- Музика й SFX (US-007-02) ------------------------------------------------------------

async def _music_duration(db: AsyncSession, asset: Asset) -> float:
    import asyncio

    from app.voice.audio import probe_duration

    return await asyncio.to_thread(probe_duration, await storage.aget(asset.s3_key))


@router.put("/episodes/{episode_id}/timeline/music", response_model=TimelineOut)
async def set_music(episode_id: int, data: MusicIn, db: AsyncSession = Depends(get_session)):
    """Обрати вже наявну музику серії (завантажену чи згенеровану)."""
    ep = await _episode(db, episode_id)
    asset = await db.get(Asset, data.asset_id)
    if not asset or asset.kind != "music" or not asset.s3_key.startswith(
            f"episodes/{ep.id}/music/"):
        raise HTTPException(404, "Музику не знайдено")
    duration = await _music_duration(db, asset)

    def apply(state):
        old = state.get("music") or {}
        state["music"] = {**(old if old.get("asset_id") == asset.id else {}),
                          "asset_id": asset.id, "volume": data.volume, "duration_s": duration,
                          "label": old.get("label") if old.get("asset_id") == asset.id
                          else asset.s3_key.rsplit("/", 1)[-1]}
    return await _edit(db, ep, apply)


@router.delete("/episodes/{episode_id}/timeline/music", response_model=TimelineOut)
async def remove_music(episode_id: int, db: AsyncSession = Depends(get_session)):
    ep = await _episode(db, episode_id)
    return await _edit(db, ep, lambda st: st.update(music=None))


@router.post("/episodes/{episode_id}/timeline/music/upload", response_model=TimelineOut,
             status_code=201)
async def upload_music(episode_id: int, file: UploadFile = File(...),
                       db: AsyncSession = Depends(get_session)):
    from app.api.storyboard import upload_music as storyboard_upload

    ep = await _episode(db, episode_id)
    out = await storyboard_upload(episode_id, file, db)
    return await set_music(ep.id, MusicIn(asset_id=out["asset_id"]), db)


@router.post("/episodes/{episode_id}/music/generate", response_model=JobOut, status_code=202)
async def generate_music(episode_id: int, data: MusicGenerateIn,
                         db: AsyncSession = Depends(get_session),
                         runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """US-007-02: музика за промптом (ACE-Step) на довжину тіла серії."""
    ep = await _episode(db, episode_id)
    await require_stage(db, episode_id, pl.Stage.ASSEMBLY)
    duration = data.duration_s or max(await service.body_duration(db, ep), 5.0)
    return await start_job(db, runner, "assembly.music", episode_id,
                           {**data.model_dump(), "duration_s": round(duration, 1)})


@router.post("/episodes/{episode_id}/timeline/sfx/{shot_id}/generate", response_model=JobOut,
             status_code=202)
async def generate_sfx(episode_id: int, shot_id: int, data: SfxGenerateIn | None = None,
                       db: AsyncSession = Depends(get_session),
                       runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """US-007-02: фолі з відео обраного дубля (MMAudio)."""
    ep = await _episode(db, episode_id)
    shot = await _shot(db, ep, shot_id)
    await require_stage(db, episode_id, pl.Stage.ASSEMBLY)
    take = (await service.selected_takes(db, ep.id)).get(shot.id)
    if take is None:
        raise HTTPException(409, f"{shot.code}: немає обраного дубля")
    return await start_job(db, runner, "assembly.sfx", episode_id, {
        "shot_id": shot.id, "prompt": (data.prompt if data else "") or shot.action,
        "duration_s": take.duration_s or shot.duration_s})


@router.post("/episodes/{episode_id}/timeline/sfx/{shot_id}/upload", response_model=TimelineOut,
             status_code=201)
async def upload_sfx(episode_id: int, shot_id: int, file: UploadFile = File(...),
                     db: AsyncSession = Depends(get_session)):
    """Власний звуковий ефект (альтернатива некомерційному MMAudio)."""
    ep = await _episode(db, episode_id)
    await _shot(db, ep, shot_id)
    name = file.filename or ""
    ext = name[name.rfind("."):].lower() if "." in name else ""
    if ext not in MUSIC_MIME:
        raise HTTPException(415, "Підтримуються: " + ", ".join(MUSIC_MIME))
    data = await file.read(MAX_UPLOAD + 1)
    if not data or len(data) > MAX_UPLOAD:
        raise HTTPException(413, "Файл порожній або завеликий")
    try:
        entry = await service.save_sfx_upload(db, ep, shot_id, data, MUSIC_MIME[ext], name)
    except Exception as e:
        raise HTTPException(422, f"Не вдалося прочитати аудіо: {e}") from e
    return await _edit(db, ep, lambda st: st["sfx"].__setitem__(str(shot_id), entry))


@router.patch("/episodes/{episode_id}/timeline/sfx/{shot_id}", response_model=TimelineOut)
async def sfx_volume(episode_id: int, shot_id: int, data: VolumeIn,
                     db: AsyncSession = Depends(get_session)):
    ep = await _episode(db, episode_id)

    def apply(state):
        entry = state["sfx"].get(str(shot_id))
        if not entry:
            raise LookupError("У шота немає SFX")
        entry["volume"] = data.volume
    return await _edit(db, ep, apply)


@router.delete("/episodes/{episode_id}/timeline/sfx/{shot_id}", response_model=TimelineOut)
async def remove_sfx(episode_id: int, shot_id: int, db: AsyncSession = Depends(get_session)):
    ep = await _episode(db, episode_id)
    return await _edit(db, ep, lambda st: st["sfx"].pop(str(shot_id), None))


@router.get("/assets/{asset_id}/media")
async def media_file(asset_id: int, db: AsyncSession = Depends(get_session)):
    """Переглянути/прослухати кліп таймлайна (відео, музика, SFX, заставка)."""
    asset = await db.get(Asset, asset_id)
    if not asset or asset.kind not in ("music", "audio", "video", "image"):
        raise HTTPException(404, "Файл не знайдено")
    return Response(await storage.aget(asset.s3_key), media_type=asset.mime or "audio/wav",
                    headers={"Cache-Control": "private, max-age=86400"})


# --- Постобробка (FR-007-02) -------------------------------------------------------------

@router.post("/episodes/{episode_id}/post", response_model=JobOut, status_code=202)
async def postprocess(episode_id: int, data: PostIn, db: AsyncSession = Depends(get_session),
                      runner: jobs.JobRunner = Depends(jobs.get_runner)):
    await _episode(db, episode_id)
    await require_stage(db, episode_id, pl.Stage.ASSEMBLY)
    if not (data.upscale or data.interpolate or data.deflicker):
        raise HTTPException(422, "Оберіть хоча б один крок постобробки")
    for kind in ("upscale", "interpolate"):
        name = getattr(data, kind)
        if name:
            try:
                registry.get_strict(kind, name)
            except registry.ProviderUnavailable as e:
                raise HTTPException(422, str(e)) from e
    if not await service.post_targets(db, episode_id, data.take_ids):
        raise HTTPException(409, "Немає обраних дублів для постобробки (плани C — це аніматик)")
    return await start_job(db, runner, "assembly.post", episode_id, data.model_dump())


# --- Фінальний рендер (US-007-03) і експорт (US-007-04) ----------------------------------------

@router.post("/episodes/{episode_id}/final/render", response_model=JobOut, status_code=202)
async def render_final(episode_id: int, db: AsyncSession = Depends(get_session),
                       runner: jobs.JobRunner = Depends(jobs.get_runner)):
    await _episode(db, episode_id)
    await require_stage(db, episode_id, pl.Stage.ASSEMBLY)
    return await start_job(db, runner, "assembly.render", episode_id, {})


@router.get("/episodes/{episode_id}/final/status", response_model=FinalStatusOut)
async def final_status(episode_id: int, db: AsyncSession = Depends(get_session)):
    ep = await _episode(db, episode_id)
    problem = await service.final_problem(db, ep)
    r = await latest_render(db, episode_id, "final")
    x = await latest_render(db, episode_id, "export")
    await db.commit()
    return FinalStatusOut(can_approve=problem is None, problem=problem,
                          render=render_out(r) if r else None,
                          export=render_out(x) if x else None)


@router.post("/episodes/{episode_id}/export", response_model=JobOut, status_code=202)
async def export(episode_id: int, db: AsyncSession = Depends(get_session),
                 runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """FR-007-04: пакет для DaVinci Resolve (.otio + FCPXML + SRT + media/)."""
    await _episode(db, episode_id)
    await require_stage(db, episode_id, pl.Stage.ASSEMBLY)
    return await start_job(db, runner, "assembly.export", episode_id, {})


@router.get("/exports/{render_id}/file")
async def export_file(render_id: int, db: AsyncSession = Depends(get_session)):
    r = await db.get(Render, render_id)
    if not r or r.kind != "export" or r.asset_id is None:
        raise HTTPException(404, "Експорт не знайдено")
    asset = await db.get(Asset, r.asset_id)
    ep = await db.get(Episode, r.episode_id)
    return Response(await storage.aget(asset.s3_key), media_type="application/zip",
                    headers={"Content-Disposition":
                             f'attachment; filename="kazkar_E{ep.number:02d}_resolve.zip"'})


# --- Шаблони серіалу (FR-007-05) ------------------------------------------------------------

@router.get("/series/{series_id}/templates", response_model=list[TemplateOut])
async def list_templates(series_id: int, db: AsyncSession = Depends(get_session)):
    if not await db.get(Series, series_id):
        raise HTTPException(404, "Серіал не знайдено")
    return [TemplateOut.model_validate(t, from_attributes=True)
            for t in (await service.templates_of(db, series_id)).values()]


@router.post("/series/{series_id}/templates/{kind}", response_model=TemplateOut,
             status_code=201)
async def upload_template(series_id: int, kind: str, file: UploadFile = File(...),
                          duration_s: float | None = Form(None),
                          db: AsyncSession = Depends(get_session)):
    series = await db.get(Series, series_id)
    if not series:
        raise HTTPException(404, "Серіал не знайдено")
    if kind not in service.TEMPLATE_KINDS:
        raise HTTPException(404, "Невідомий шаблон: intro | outro | endcard | lut")
    name = file.filename or ""
    ext = name[name.rfind("."):].lower() if "." in name else ""
    allowed = TEMPLATE_MIME[kind]
    if ext not in allowed:
        raise HTTPException(415, "Підтримуються: " + ", ".join(allowed))
    if duration_s is not None and not 0.5 <= duration_s <= 30:
        raise HTTPException(422, "Тривалість заставки — від 0.5 до 30 с")
    data = await file.read(MAX_UPLOAD + 1)
    if not data or len(data) > MAX_UPLOAD:
        raise HTTPException(413, "Файл порожній або завеликий")
    try:
        tpl = await service.save_template(db, series, kind, data, allowed[ext], name, duration_s)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    except Exception as e:  # FFmpeg не зміг прочитати файл
        raise HTTPException(422, f"Не вдалося прочитати файл: {e}") from e
    await db.commit()
    return TemplateOut.model_validate(tpl, from_attributes=True)


@router.delete("/series/{series_id}/templates/{kind}", status_code=204)
async def delete_template(series_id: int, kind: str, db: AsyncSession = Depends(get_session)):
    tpl = (await service.templates_of(db, series_id)).get(kind)
    if tpl:
        await db.delete(tpl)
        await db.commit()


@router.get("/series/{series_id}/templates/{kind}/file")
async def template_file(series_id: int, kind: str, db: AsyncSession = Depends(get_session)):
    tpl: SeriesTemplate | None = (await service.templates_of(db, series_id)).get(kind)
    if not tpl:
        raise HTTPException(404, "Шаблон не знайдено")
    asset = await db.get(Asset, tpl.asset_id)
    return Response(await storage.aget(asset.s3_key), media_type=asset.mime)
