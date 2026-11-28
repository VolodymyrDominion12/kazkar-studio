"""Spec 007: стан таймлайна в БД, шаблони серіалу, задачі монтажу."""

import asyncio
import io
import logging
import random
import zipfile

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import storage
from app.api.series import touch_stage
from app.assembly import render as ff
from app.assembly import timeline as tl
from app.jobs import handler
from app.ledger import EXT, store_result
from app.models import (
    Asset,
    AudioClip,
    Character,
    Episode,
    Job,
    Line,
    Render,
    Series,
    SeriesTemplate,
    Shot,
    Take,
    Timeline,
)
from app.pipeline.stages import Stage
from app.providers import registry
from app.providers.base import ProviderResult
from app.script.service import episode_shots
from app.storyboard.service import latest_render

log = logging.getLogger(__name__)

TEMPLATE_KINDS = ("intro", "outro", "endcard", "lut")
DEFAULT_ENDCARD_S = 5.0
POST_STEPS = ("upscale", "interpolate", "deflicker")  # FR-007-02: саме в такому порядку


def asset_url(asset_id: int) -> str:
    return f"kazkar://assets/{asset_id}"


# --- Вхідні дані -----------------------------------------------------------------------

async def selected_takes(db: AsyncSession, episode_id: int) -> dict[int, Take]:
    rows = (await db.scalars(select(Take).join(Shot, Take.shot_id == Shot.id).where(
        Shot.episode_id == episode_id, Take.status == "selected"))).all()
    return {t.shot_id: t for t in rows}


async def shot_inputs(db: AsyncSession, episode_id: int) -> list[tl.ShotIn]:
    shots = await episode_shots(db, episode_id)
    takes = await selected_takes(db, episode_id)
    animatic = await latest_render(db, episode_id)
    segments = (animatic.settings.get("segments") or {}) if animatic else {}
    ids = [s.id for s in shots]
    lines = (await db.scalars(select(Line).where(Line.shot_id.in_(ids))
                              .order_by(Line.order, Line.id))).all() if ids else []
    clips = {c.line_id: c for c in (await db.scalars(select(AudioClip).where(
        AudioClip.line_id.in_([ln.id for ln in lines]),
        AudioClip.selected.is_(True)))).all()} if lines else {}
    names = dict((await db.execute(select(Character.id, Character.name))).all())
    by_shot: dict[int, list[tl.LineIn]] = {}
    for ln in lines:
        c = clips.get(ln.id)
        by_shot.setdefault(ln.shot_id, []).append(tl.LineIn(
            ln.id, ln.text, names.get(ln.character_id, "Оповідач"), ln.duration_s,
            c.asset_id if c else None, c.duration_s if c else 0.0))
    out = []
    for s in shots:
        t = takes.get(s.id)
        out.append(tl.ShotIn(
            s.id, s.code, s.duration_s, t.id if t else None,
            (t.post_asset_id or t.asset_id) if t else None, t.duration_s if t else 0.0,
            (f"дубль #{t.id}" + (" (пост)" if t.post_asset_id else "")) if t else "",
            segments.get(str(s.id)), by_shot.get(s.id, [])))
    return out


async def templates_of(db: AsyncSession, series_id: int) -> dict[str, SeriesTemplate]:
    rows = (await db.scalars(select(SeriesTemplate).where(
        SeriesTemplate.series_id == series_id))).all()
    return {r.kind: r for r in rows}


async def _timeline_row(db: AsyncSession, episode_id: int) -> Timeline:
    row = await db.get(Timeline, episode_id)
    if row is None:
        row = Timeline(episode_id=episode_id, data=tl.empty_state(), otio={})
        db.add(row)
        await db.flush()
    return row


async def current(db: AsyncSession, ep: Episode) -> tuple[Timeline, dict, tl.Resolved]:
    """Стан, узгоджений з обраними дублями, і розв'язаний таймлайн. OTIO оновлюється за потреби."""
    row = await _timeline_row(db, ep.id)
    shots = await shot_inputs(db, ep.id)
    state = tl.sync_state(row.data, shots)
    tpls = await templates_of(db, ep.series_id)
    lut = tpls.get("lut")
    use_lut = state["render"].get("lut", True)
    resolved = tl.resolve(state, shots, [
        tl.TemplateIn(k, t.asset_id, t.duration_s, t.has_audio)
        for k, t in tpls.items() if k != "lut"],
        ep.aspect, (lut.asset_id if lut else 0) if use_lut else None)
    otio = tl.to_otio(resolved, f"Серія {ep.number}: {ep.title}", asset_url)
    if state != row.data or otio != row.otio:
        row.data, row.otio = state, otio
        await db.flush()
    return row, state, resolved


async def save_state(db: AsyncSession, ep: Episode, state: dict) -> tl.Resolved:
    """Правка користувача: зберегти стан, перебудувати OTIO, позначити етап монтажу зміненим."""
    row = await _timeline_row(db, ep.id)
    row.data = state
    await db.flush()
    _, _, resolved = await current(db, ep)
    await touch_stage(db, ep.id, Stage.ASSEMBLY)
    return resolved


def find_clip(state: dict, shot_id: int) -> dict:
    for c in state["clips"]:
        if c["shot_id"] == shot_id:
            return c
    raise LookupError("Шота немає в таймлайні")


def move_clip(state: dict, shot_id: int, direction: str) -> None:
    clips = state["clips"]
    i = clips.index(find_clip(state, shot_id))
    j = i - 1 if direction == "up" else i + 1
    if 0 <= j < len(clips):
        clips[i], clips[j] = clips[j], clips[i]


# --- Свіжість фінального рендера --------------------------------------------------------

async def final_problem(db: AsyncSession, ep: Episode) -> str | None:
    render = await latest_render(db, ep.id, "final")
    if render is None or render.asset_id is None:
        return "Спершу зробіть фінальний рендер"
    _, _, resolved = await current(db, ep)
    if render.settings.get("fingerprint") != tl.fingerprint(resolved):
        return "Фінальний рендер застарів: таймлайн змінився — відрендеріть знову"
    return None


async def generation_problem(db: AsyncSession, episode_id: int) -> str | None:
    """Ст. 5 / spec 007: генерацію можна затвердити, лише коли кожен шот має обраний дубль."""
    shots = await episode_shots(db, episode_id)
    takes = await selected_takes(db, episode_id)
    missing = [s.code for s in shots if s.id not in takes]
    if not shots:
        return "Немає шотів"
    if missing:
        return "Немає обраного дубля: " + ", ".join(missing[:10]) + \
            (f" і ще {len(missing) - 10}" if len(missing) > 10 else "")
    return None


# --- Шаблони серіалу (FR-007-05) ----------------------------------------------------------

async def save_template(db: AsyncSession, series: Series, kind: str, data: bytes, mime: str,
                        filename: str, duration_s: float | None = None) -> SeriesTemplate:
    if kind not in TEMPLATE_KINDS:
        raise ValueError(f"Невідомий шаблон: {kind}")
    has_audio = False
    if kind == "lut":
        if not ff.valid_cube(data.decode(errors="replace")):
            raise ValueError("Це не 3D LUT у форматі .cube (немає LUT_3D_SIZE)")
        asset_kind, duration = "lut", 0.0
    elif kind == "endcard":
        if not mime.startswith("image/"):
            raise ValueError("Кінцева заставка — зображення (PNG/JPG)")
        asset_kind, duration = "image", float(duration_s or DEFAULT_ENDCARD_S)
    else:
        info = await asyncio.to_thread(ff.media_info, data)
        if not info["has_video"] or info["duration_s"] <= 0:
            raise ValueError("Інтро/аутро має бути відеофайлом")
        asset_kind, duration, has_audio = "video", info["duration_s"], info["has_audio"]
    res = ProviderResult(data=data, mime=mime, provider="upload", model=f"template-{kind}",
                         license="own-or-licensed", commercial_ok=True,
                         params={"filename": filename})
    asset = await store_result(
        db, key_prefix=f"series/{series.id}/templates/{kind}_{random.getrandbits(40):010x}",
        kind=asset_kind, result=res)
    await db.execute(delete(SeriesTemplate).where(SeriesTemplate.series_id == series.id,
                                                  SeriesTemplate.kind == kind))
    tpl = SeriesTemplate(series_id=series.id, kind=kind, asset_id=asset.id,
                         duration_s=round(duration, 3), has_audio=has_audio, filename=filename)
    db.add(tpl)
    await db.flush()
    return tpl


async def save_sfx_upload(db: AsyncSession, ep: Episode, shot_id: int, data: bytes, mime: str,
                          filename: str) -> dict:
    from app.voice.audio import probe_duration

    duration = await asyncio.to_thread(probe_duration, data)
    res = ProviderResult(data=data, mime=mime, provider="upload", model="sfx-file",
                         license="own-or-licensed", commercial_ok=True, duration_s=duration,
                         params={"filename": filename})
    asset = await store_result(db, key_prefix=f"episodes/{ep.id}/sfx/upload_"
                               f"{random.getrandbits(40):010x}", kind="audio", result=res,
                               shot_id=shot_id, episode_id=ep.id)
    return {"asset_id": asset.id, "duration_s": duration, "volume": tl.SFX_VOLUME,
            "align": "clip", "label": filename}


# --- Задачі -------------------------------------------------------------------------------

async def _bytes(db: AsyncSession, asset_id: int, cache: dict[int, bytes] | None = None) -> bytes:
    if cache is not None and asset_id in cache:
        return cache[asset_id]
    data = await storage.aget((await db.get(Asset, asset_id)).s3_key)
    if cache is not None:
        cache[asset_id] = data
    return data


async def body_duration(db: AsyncSession, ep: Episode) -> float:
    _, _, r = await current(db, ep)
    return round(r.body_end - r.body_start, 2)


@handler("assembly.music")
async def generate_music(db: AsyncSession, job: Job) -> dict:
    """US-007-02: музика за промптом (ACE-Step) → у таймлайн."""
    ep = await db.get(Episode, job.episode_id)
    p = job.payload
    duration = float(p.get("duration_s") or await body_duration(db, ep) or 30)
    provider = registry.get("music")
    res = await provider.music(p["prompt"], duration, instrumental=p.get("instrumental", True),
                               seed=p.get("seed"))
    asset = await store_result(db, key_prefix=f"episodes/{ep.id}/music/gen_{job.id}",
                               kind="music", result=res, prompt=p["prompt"],
                               episode_id=ep.id, job_id=job.id)
    _, state, _ = await current(db, ep)
    state["music"] = {"asset_id": asset.id, "duration_s": res.duration_s or duration,
                      "volume": float(p.get("volume") or tl.MUSIC_VOLUME),
                      "label": f"{provider.name}: {p['prompt'][:60]}"}
    await save_state(db, ep, state)
    await db.commit()
    return {"asset_id": asset.id, "duration_s": res.duration_s, "cost_usd": res.cost_usd}


@handler("assembly.sfx")
async def generate_sfx(db: AsyncSession, job: Job) -> dict:
    """US-007-02: фолі з відео обраного дубля (MMAudio) → SFX шоту."""
    ep = await db.get(Episode, job.episode_id)
    shot = await db.get(Shot, job.payload["shot_id"])
    take = (await selected_takes(db, ep.id)).get(shot.id)
    if take is None:
        raise ValueError(f"{shot.code}: немає обраного дубля")
    source = take.post_asset_id or take.asset_id
    video = await _bytes(db, source)
    prompt = job.payload.get("prompt") or shot.action
    duration = take.duration_s or shot.duration_s
    provider = registry.get("sfx")
    res = await provider.foley(video, prompt, duration)
    asset = await store_result(db, key_prefix=f"episodes/{ep.id}/sfx/{shot.code}_{job.id}",
                               kind="audio", result=res, prompt=prompt, shot_id=shot.id,
                               episode_id=ep.id, job_id=job.id, ref_asset_ids=[source])
    _, state, _ = await current(db, ep)
    state["sfx"][str(shot.id)] = {"asset_id": asset.id, "duration_s": res.duration_s or duration,
                                  "volume": tl.SFX_VOLUME, "align": "take",
                                  "label": f"{provider.name}: {prompt[:60]}",
                                  "commercial_ok": res.commercial_ok}
    await save_state(db, ep, state)
    await db.commit()
    return {"asset_id": asset.id, "cost_usd": res.cost_usd, "commercial_ok": res.commercial_ok}


async def post_targets(db: AsyncSession, episode_id: int, take_ids: list[int] | None
                       ) -> list[Take]:
    takes = list((await selected_takes(db, episode_id)).values())
    if take_ids:
        wanted = set(take_ids)
        takes = [t for t in takes if t.id in wanted]
    return [t for t in takes if t.asset_id and t.provider != "ffmpeg"]  # C — уже аніматик


def post_estimate(takes: list[Take], payload: dict) -> float:
    total = 0.0
    for step in ("upscale", "interpolate"):
        if payload.get(step):
            p = registry.get_strict(step, payload[step])
            total += sum(p.estimate_cost(t.duration_s) for t in takes)
    return round(total, 4)


@handler("assembly.post")
async def postprocess(db: AsyncSession, job: Job) -> dict:
    """FR-007-02: апскейл → інтерполяція → дефлікер. Кожен крок — асет із посиланням на попередній."""
    ep = await db.get(Episode, job.episode_id)
    p = job.payload
    takes = await post_targets(db, ep.id, p.get("take_ids"))
    steps = [s for s in POST_STEPS if p.get(s)]
    if not steps:
        raise ValueError("Не обрано жодного кроку постобробки")
    done, failed, spent, errors = 0, 0, 0.0, []
    shot_codes = dict((await db.execute(select(Shot.id, Shot.code).where(
        Shot.id.in_([t.shot_id for t in takes])))).all()) if takes else {}
    for i, take in enumerate(takes):
        code = shot_codes.get(take.shot_id, "")
        take_id = take.id
        try:
            async with db.begin_nested():
                prev_id = take.asset_id
                data = await _bytes(db, prev_id)
                for step in steps:
                    if step == "upscale":
                        res = await registry.get_strict("upscale", p[step]).upscale(
                            data, aspect=ep.aspect)
                    elif step == "interpolate":
                        res = await registry.get_strict("interpolate", p[step]).interpolate(
                            data, factor=int(p.get("factor", 2)))
                    else:
                        res = ProviderResult(
                            data=await asyncio.to_thread(ff.deflicker, data), mime="video/mp4",
                            provider="ffmpeg", model="deflicker", license="derived",
                            commercial_ok=True)
                    asset = await store_result(
                        db, key_prefix=f"episodes/{ep.id}/post/{code}_take{take.id}_{step}",
                        kind="video", result=res, shot_id=take.shot_id, episode_id=ep.id,
                        job_id=job.id, ref_asset_ids=[prev_id])
                    spent += res.cost_usd
                    prev_id, data = asset.id, res.data
                take.post_asset_id = prev_id
                take.params = {**(take.params or {}), "post": steps}
            done += 1
        except Exception as e:
            log.exception("Post-processing of take %s failed", take_id)
            await db.refresh(take)
            errors.append(f"{code}: {e}"[:300])
            failed += 1
        job.progress = round(0.1 + 0.9 * (i + 1) / max(len(takes), 1), 2)
        await db.commit()
    if done:
        await touch_stage(db, ep.id, Stage.ASSEMBLY)
        await db.commit()
    return {"takes": len(takes), "done": done, "failed": failed, "steps": steps,
            "spent_usd": round(spent, 4), "errors": errors}


async def _lut_text(db: AsyncSession, r: tl.Resolved) -> str | None:
    if r.lut_asset_id is None:
        return None
    if r.lut_asset_id == 0:
        return ff.default_lut()
    return (await _bytes(db, r.lut_asset_id)).decode(errors="replace")


@handler("assembly.render")
async def render_final(db: AsyncSession, job: Job) -> dict:
    """US-007-03: фінальний MP4 1080p з єдиним LUT, зерном і гучністю −14 LUFS."""
    ep = await db.get(Episode, job.episode_id)
    _, _, r = await current(db, ep)
    await db.commit()
    cache: dict[int, bytes] = {}
    video = [ff.FinalVideo(await _bytes(db, v.asset_id, cache) if v.asset_id else None,
                           v.duration, v.source_in, v.still, v.grade) for v in r.video]
    audio = [ff.FinalAudio(await _bytes(db, a.asset_id, cache), a.start, a.duration, a.source_in,
                           a.volume, a.loop, a.fade_out) for a in r.audio]
    lut = await _lut_text(db, r)
    job.progress = 0.3
    await db.commit()
    out = await asyncio.to_thread(ff.render_final, video, audio, ep.aspect, r.grain, lut)
    refs = sorted({*(v.asset_id for v in r.video if v.asset_id), *(a.asset_id for a in r.audio),
                   *([r.lut_asset_id] if r.lut_asset_id else [])})
    w, h = tl.SIZES.get(ep.aspect, tl.SIZES["16:9"])
    res = ProviderResult(data=out.video, mime="video/mp4", provider="ffmpeg",
                         model="final-1080p", license="derived", commercial_ok=True,
                         duration_s=out.duration_s,
                         params={"size": f"{w}x{h}", "grain": r.grain, "lut": r.lut_asset_id,
                                 "loudnorm_lufs": ff.TARGET_LUFS})
    asset = await store_result(db, key_prefix=f"episodes/{ep.id}/final/final_{job.id}",
                               kind="video", result=res, episode_id=ep.id, job_id=job.id,
                               ref_asset_ids=refs)
    db.add(Render(episode_id=ep.id, kind="final", asset_id=asset.id, duration_s=out.duration_s,
                  settings={"fingerprint": tl.fingerprint(r), "warnings": r.warnings,
                            "loudness": out.loudness, "grain": r.grain,
                            "size": f"{w}x{h}"}))
    await touch_stage(db, ep.id, Stage.ASSEMBLY)
    await db.commit()
    return {"duration_s": out.duration_s, "warnings": r.warnings, "size": f"{w}x{h}"}


EXPORT_README = """Kazkar Studio — пакет для DaVinci Resolve
=========================================

1. Розпакуйте архів у постійну папку (шляхи до медіа відносні: media/...).
2. Resolve → File → Import → Timeline… → оберіть timeline.otio
   (або timeline.fcpxml, якщо OTIO недоступний у вашій версії).
3. Якщо Resolve не знайшов файли — Relink Media → вкажіть папку media.
4. Субтитри: File → Import → Subtitle… → subtitles.srt.

Доріжки: V1 — відео; A — голос, музика, SFX, звук заставок.
Звук самих дублів не використовується: голос іде окремою чистою доріжкою.
Кольорокорекція (LUT, зерно) у пакет не «впечена» — LUT лежить у media/, якщо є.
"""


@handler("assembly.export")
async def export_package(db: AsyncSession, job: Job) -> dict:
    """US-007-04 / FR-007-04: .otio + FCPXML + SRT + папка медіа → ZIP."""
    ep = await db.get(Episode, job.episode_id)
    _, _, r = await current(db, ep)
    ids = sorted({*(v.asset_id for v in r.video if v.asset_id), *(a.asset_id for a in r.audio)})
    assets = {a.id: a for a in (await db.scalars(select(Asset).where(Asset.id.in_(ids)))).all()} \
        if ids else {}
    codes = dict((await db.execute(select(Shot.id, Shot.code).where(
        Shot.episode_id == ep.id))).all())
    names: dict[int, str] = {}  # лише ASCII: Resolve на Windows не любить кирилицю в шляхах
    for v in r.video:
        if v.asset_id and v.asset_id not in names:
            what = f"{codes.get(v.shot_id, '')}_take{v.take_id}" if v.take_id else \
                codes.get(v.shot_id) or v.kind
            names[v.asset_id] = f"V_{what}_{v.asset_id}"
    for a in r.audio:
        names.setdefault(a.asset_id, f"A_{a.role}_{a.asset_id}")

    def fname(aid: int) -> str:
        a = assets[aid]
        return f"media/{names[aid]}.{EXT.get(a.mime, a.s3_key.rsplit('.', 1)[-1])}"

    title = f"Серія {ep.number}: {ep.title}"
    otio = tl.to_otio(r, title, fname)
    fcpxml = tl.to_fcpxml(r, title, fname, lambda aid: assets[aid].kind
                          if assets[aid].kind in ("video", "image") else "audio")
    files = {fname(aid): await _bytes(db, aid) for aid in ids}
    lut = await _lut_text(db, r)
    job.progress = 0.5
    await db.commit()

    def build() -> bytes:
        import json

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("timeline.otio", json.dumps(otio, ensure_ascii=False, indent=2))
            z.writestr("timeline.fcpxml", fcpxml)
            z.writestr("subtitles.srt", tl.to_srt(r))
            z.writestr("README.txt", EXPORT_README)
            if lut:
                z.writestr("media/grade.cube", lut)
            for path, data in files.items():
                z.writestr(zipfile.ZipInfo(path), data, compress_type=zipfile.ZIP_STORED)
        return buf.getvalue()

    data = await asyncio.to_thread(build)
    res = ProviderResult(data=data, mime="application/zip", provider="ffmpeg",
                         model="resolve-export", license="derived", commercial_ok=True,
                         params={"files": len(files)})
    asset = await store_result(db, key_prefix=f"episodes/{ep.id}/exports/resolve_{job.id}",
                               kind="other", result=res, episode_id=ep.id, job_id=job.id,
                               ref_asset_ids=ids)
    db.add(Render(episode_id=ep.id, kind="export", asset_id=asset.id, duration_s=r.duration,
                  settings={"files": len(files), "warnings": r.warnings}))
    await db.commit()
    return {"files": len(files), "size_bytes": len(data)}
