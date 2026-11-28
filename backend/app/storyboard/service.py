"""Spec 005: кадри сторіборду, правки, рендер аніматика, свіжість для шлюзу."""

import asyncio
import random

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import storage
from app.api.series import touch_stage
from app.assets.prompts import NEGATIVE
from app.assets.service import approved_refs, ref_bytes, spec_of
from app.jobs import handler
from app.ledger import store_result
from app.models import (
    Asset,
    AudioClip,
    Episode,
    Frame,
    Job,
    Line,
    Location,
    Render,
    Scene,
    Series,
    Shot,
)
from app.pipeline.stages import Stage
from app.providers import registry
from app.providers.base import ProviderResult
from app.script.service import episode_shots
from app.storyboard import prompts
from app.storyboard.render import Segment, Voice, render_animatic
from app.voice.timing import GAP_S, LEAD_IN_S, estimate_line_s

MAX_VARIANTS = 4


async def shot_frames(db: AsyncSession, shot_id: int) -> list[Frame]:
    return list((await db.scalars(select(Frame).where(Frame.shot_id == shot_id)
                                  .order_by(Frame.variant))).all())


async def selected_frame(db: AsyncSession, shot_id: int) -> Frame | None:
    return await db.scalar(select(Frame).where(Frame.shot_id == shot_id,
                                               Frame.selected.is_(True)))


async def _frame_bytes(db: AsyncSession, frame: Frame) -> bytes:
    asset = await db.get(Asset, frame.asset_id)
    return await storage.aget(asset.s3_key)


async def _add_frame(db: AsyncSession, shot: Shot, result: ProviderResult, prompt: str,
                     job: Job, ref_ids: list[int], select_it: bool, edit_of: int | None = None,
                     instruction: str = "") -> Frame:
    last = await db.scalar(select(func.max(Frame.variant)).where(Frame.shot_id == shot.id))
    variant = (last or 0) + 1
    asset = await store_result(
        db, key_prefix=f"episodes/{shot.episode_id}/frames/{shot.code}_v{variant}",
        kind="image", result=result, prompt=prompt, shot_id=shot.id,
        episode_id=shot.episode_id, job_id=job.id, ref_asset_ids=ref_ids,
    )
    if select_it:
        for f in await shot_frames(db, shot.id):
            f.selected = False
    frame = Frame(shot_id=shot.id, asset_id=asset.id, variant=variant, selected=select_it,
                  edit_of=edit_of, instruction=instruction)
    db.add(frame)
    await db.flush()
    return frame


async def build_prompt(db: AsyncSession, series: Series, shot: Shot) -> tuple[str, list[int]]:
    """FR-005-01 + APPROVED_REFS (spec 004). Повертає (промпт, id референсних кадрів)."""
    scene = await db.get(Scene, shot.scene_id) if shot.scene_id else None
    loc = await db.get(Location, scene.location_id) if scene and scene.location_id else None
    spec = prompts.ShotSpec(code=shot.code, framing=shot.framing, action=shot.action,
                            camera=shot.camera, fixed_details=shot.fixed_details,
                            flex_details=shot.flex_details, location=loc.name if loc else "")
    prompt = prompts.frame_prompt(series.style_preset, spec,
                                  [spec_of(c) for c in shot.characters])
    refs = await approved_refs(db, [c.id for c in shot.characters], loc.id if loc else None)
    return prompt, [r.id for r in refs]


@handler("storyboard.frames")
async def generate_frames(db: AsyncSession, job: Job) -> dict:
    """US-005-01: 3–4 варіанти ключового кадру на шот."""
    ep = await db.get(Episode, job.episode_id)
    series = await db.get(Series, ep.series_id)
    variants = max(1, min(int(job.payload.get("variants", 3)), MAX_VARIANTS))
    wanted = set(job.payload.get("shot_ids") or [])
    shots = [s for s in await episode_shots(db, ep.id) if not wanted or s.id in wanted]
    image = registry.get("image")
    from app.models import ReferenceImage

    created, total = 0, len(shots) * variants
    for shot in shots:
        prompt, ref_ids = await build_prompt(db, series, shot)
        refs = [await db.get(ReferenceImage, rid) for rid in ref_ids]
        data = await ref_bytes(db, refs)
        has_selected = await selected_frame(db, shot.id) is not None
        for v in range(variants):
            res = await image.generate(prompt, refs=data, aspect=ep.aspect,
                                       negative_prompt=NEGATIVE,
                                       seed=random.randint(0, 2**31 - 1))
            await _add_frame(db, shot, res, prompt, job, [r.asset_id for r in refs],
                             select_it=not has_selected and v == 0)
            created += 1
            job.progress = round(0.1 + 0.9 * created / total, 2)
            await db.commit()
    await touch_stage(db, ep.id, Stage.STORYBOARD)
    await db.commit()
    return {"frames": created, "shots": len(shots), "provider": image.name}


@handler("storyboard.edit")
async def edit_frame(db: AsyncSession, job: Job) -> dict:
    """US-005-02: точкова правка («прибери чашку») → новий обраний варіант."""
    base = await db.get(Frame, job.payload["frame_id"])
    if base is None:
        raise LookupError("Кадр не знайдено")
    shot = await db.get(Shot, base.shot_id)
    ep = await db.get(Episode, shot.episode_id)
    instruction = job.payload["instruction"]
    prompt = prompts.edit_prompt(instruction)
    res = await registry.get("image").generate(prompt, refs=[await _frame_bytes(db, base)],
                                               aspect=ep.aspect, negative_prompt=NEGATIVE)
    frame = await _add_frame(db, shot, res, prompt, job, [base.asset_id], select_it=True,
                             edit_of=base.id, instruction=instruction)
    await touch_stage(db, ep.id, Stage.STORYBOARD)
    await db.commit()
    return {"frame_id": frame.id, "variant": frame.variant}


async def select_frame(db: AsyncSession, frame: Frame) -> None:
    shot = await db.get(Shot, frame.shot_id)
    for f in await shot_frames(db, shot.id):
        f.selected = f.id == frame.id
    await touch_stage(db, shot.episode_id, Stage.STORYBOARD)


# --- Аніматик ----------------------------------------------------------------------

async def _selected_clips(db: AsyncSession, shot_ids: list[int]) -> dict[int, list]:
    """shot_id → [(Line, AudioClip | None)] у порядку реплік."""
    if not shot_ids:
        return {}
    lines = (await db.scalars(select(Line).where(Line.shot_id.in_(shot_ids))
                              .order_by(Line.order, Line.id))).all()
    clips = {c.line_id: c for c in (await db.scalars(select(AudioClip).where(
        AudioClip.line_id.in_([ln.id for ln in lines]),
        AudioClip.selected.is_(True)))).all()} if lines else {}
    out: dict[int, list] = {}
    for ln in lines:
        out.setdefault(ln.shot_id, []).append((ln, clips.get(ln.id)))
    return out


async def fingerprint(db: AsyncSession, episode_id: int) -> list:
    """Стан серії, від якого залежить аніматик: шоти, тривалості, обрані кадри й дублі."""
    shots = await episode_shots(db, episode_id)
    clips = await _selected_clips(db, [s.id for s in shots])
    out = []
    for s in shots:
        f = await selected_frame(db, s.id)
        out.append([s.id, round(s.duration_s, 2), f.id if f else None,
                    [c.id if c else None for _, c in clips.get(s.id, [])]])
    return out


async def latest_render(db: AsyncSession, episode_id: int, kind: str = "animatic") -> Render | None:
    return await db.scalar(select(Render).where(Render.episode_id == episode_id,
                                                Render.kind == kind)
                           .order_by(Render.id.desc()).limit(1))


async def animatic_problem(db: AsyncSession, episode_id: int) -> str | None:
    """FR-005-04 / ст. 5: чому аніматик не можна затвердити (None — можна)."""
    render = await latest_render(db, episode_id)
    if render is None or render.asset_id is None:
        return "Спершу зберіть аніматик"
    if render.settings.get("fingerprint") != await fingerprint(db, episode_id):
        return "Аніматик застарів: після збірки змінилися кадри, озвучка чи тривалості — зберіть його знову"
    return None


@handler("animatic.render")
async def render_episode(db: AsyncSession, job: Job) -> dict:
    """US-005-03: кадри + наїзд + озвучка + чорнова музика → MP4."""
    ep = await db.get(Episode, job.episode_id)
    shots = await episode_shots(db, ep.id)
    if not shots:
        raise ValueError("Немає шотів для аніматика")
    clips = await _selected_clips(db, [s.id for s in shots])
    segments, voices, warnings, input_assets = [], [], [], []
    frames: dict[int, Frame | None] = {}
    t = 0.0
    for s in shots:
        frame = await selected_frame(db, s.id)
        frames[s.id] = frame
        if frame is None:
            warnings.append(f"{s.code}: немає обраного кадру — сірий плейсхолдер")
        else:
            input_assets.append(frame.asset_id)
        segments.append(Segment(s.duration_s, s.camera,
                                await _frame_bytes(db, frame) if frame else None))
        cursor = t + LEAD_IN_S
        for line, clip in clips.get(s.id, []):
            if clip is not None:
                asset = await db.get(Asset, clip.asset_id)
                voices.append(Voice(cursor, await storage.aget(asset.s3_key)))
                input_assets.append(clip.asset_id)
            else:
                warnings.append(f"{s.code}: репліка «{line.text[:30]}» не озвучена")
            cursor += (line.duration_s or estimate_line_s(line.text)) + GAP_S
        t += s.duration_s
    music = None
    music_id = job.payload.get("music_asset_id")
    if music_id:
        m = await db.get(Asset, music_id)
        if m is None or m.kind != "music":
            raise ValueError("Файл музики не знайдено")
        music = await storage.aget(m.s3_key)
        input_assets.append(m.id)
    job.progress = 0.3
    await db.commit()

    result = await asyncio.to_thread(render_animatic, segments, voices, music, ep.aspect)

    def derived(data: bytes, refs: list[int]) -> ProviderResult:
        return ProviderResult(data=data, mime="video/mp4", provider="ffmpeg",
                              model="animatic-kenburns", license="derived",
                              commercial_ok=True, params={"aspect": ep.aspect},
                              duration_s=result.duration_s)

    seg_assets, final_ready = {}, []
    for s, data in zip(shots, result.segments, strict=True):
        f = frames[s.id]
        a = await store_result(db, key_prefix=f"episodes/{ep.id}/animatic/segments/{s.code}",
                               kind="video", result=derived(data, []), shot_id=s.id,
                               episode_id=ep.id, job_id=job.id,
                               ref_asset_ids=[f.asset_id] if f else [])
        seg_assets[str(s.id)] = a.id
        if s.branch == "C" and f is not None:
            final_ready.append(s.id)  # FR-005-03: план гілки C уже готовий
    asset = await store_result(db, key_prefix=f"episodes/{ep.id}/animatic/animatic_{job.id}",
                               kind="video", result=derived(result.video, input_assets),
                               episode_id=ep.id, job_id=job.id, ref_asset_ids=input_assets)
    render = Render(episode_id=ep.id, kind="animatic", asset_id=asset.id,
                    duration_s=result.duration_s, settings={
                        "fingerprint": await fingerprint(db, ep.id),
                        "segments": seg_assets, "final_ready": final_ready,
                        "warnings": warnings, "music_asset_id": music_id,
                    })
    db.add(render)
    await touch_stage(db, ep.id, Stage.ANIMATIC)
    await db.commit()
    return {"render_id": render.id, "duration_s": result.duration_s,
            "final_ready": len(final_ready), "warnings": warnings}


async def save_music(db: AsyncSession, episode_id: int, data: bytes, mime: str,
                     filename: str) -> Asset:
    res = ProviderResult(data=data, mime=mime, provider="upload", model="draft-music",
                         license="own-or-licensed", commercial_ok=True,
                         params={"filename": filename})
    asset = await store_result(db, key_prefix=f"episodes/{episode_id}/music/"
                               f"{random.getrandbits(40):010x}", kind="music", result=res,
                               episode_id=episode_id)
    return asset


async def latest_music(db: AsyncSession, episode_id: int) -> Asset | None:
    return await db.scalar(select(Asset).where(
        Asset.kind == "music", Asset.s3_key.like(f"episodes/{episode_id}/music/%"))
        .order_by(Asset.id.desc()).limit(1))
