"""Spec 006: маршрутизатор A/B/C, дублі, тест трьох шотів, ланцюгування."""

import asyncio
import logging
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import storage
from app.api.series import touch_stage
from app.assets.service import approved_refs
from app.generation import prompts
from app.jobs import handler
from app.ledger import store_result
from app.models import Asset, AudioClip, Character, Episode, Job, Line, Series, Shot, Take
from app.pipeline.stages import Stage
from app.providers import registry
from app.script.service import episode_shots
from app.storyboard.service import latest_render, selected_frame
from app.voice.audio import mix_at
from app.voice.timing import GAP_S, LEAD_IN_S, estimate_line_s

log = logging.getLogger(__name__)


@dataclass
class Planned:
    shot: Shot
    route: str  # A | B | C
    model: str  # ключ моделі (для A — "lipsync", для C — "animatic")
    note: str = ""


def _motion(shot: Shot) -> prompts.MotionShot:
    return prompts.MotionShot(shot.code, shot.framing, shot.action, shot.camera, shot.branch,
                              shot.duration_s, bool(shot.dialogue.strip()))


async def _voiced_lines(db: AsyncSession, shot_id: int) -> list[tuple[Line, AudioClip | None]]:
    lines = (await db.scalars(select(Line).where(Line.shot_id == shot_id)
                              .order_by(Line.order, Line.id))).all()
    out = []
    for ln in lines:
        clip = await db.scalar(select(AudioClip).where(AudioClip.line_id == ln.id,
                                                       AudioClip.selected.is_(True)))
        out.append((ln, clip))
    return out


async def plan(db: AsyncSession, episode_id: int, payload: dict) -> list[Planned]:
    """Що саме згенерує задача — спільне для запуску і прогнозу (FR-006-04)."""
    shots = await episode_shots(db, episode_id)
    by_id = {s.id: s for s in shots}
    if payload.get("test_run"):
        picked = prompts.pick_three([_motion(s) for s in shots])
        targets = [next(s for s in shots if s.code == m.code) for m in picked]
    elif payload.get("shot_ids"):
        targets = [by_id[i] for i in payload["shot_ids"] if i in by_id]
    else:  # уся серія: шоти без обраного дубля
        selected = set((await db.scalars(select(Take.shot_id).where(
            Take.shot_id.in_(by_id), Take.status == "selected"))).all()) if by_id else set()
        targets = [s for s in shots if s.id not in selected]
    models = payload.get("models") or [None]
    takes = max(1, min(int(payload.get("takes", 1)), 4))
    out: list[Planned] = []
    for s in targets:
        if s.branch == "C" and not payload.get("test_run"):
            out.append(Planned(s, "C", "animatic"))  # FR-005-03: план уже готовий
            continue
        route, note = s.branch if s.branch in ("A", "B") else "B", ""
        if route == "A" and not any(c for _, c in await _voiced_lines(db, s.id)):
            route, note = "B", "гілка A без озвучки — згенеровано як B (без ліпсінку)"
        for model in (models if route == "B" else ["lipsync"]):
            out.extend(Planned(s, route, model or "", note) for _ in range(takes))
    return out


async def shot_audio(db: AsyncSession, shot: Shot) -> tuple[bytes | None, list[int]]:
    """Озвучка шоту однією доріжкою з тими ж паузами, що й в аніматику."""
    clips, cursor, ids = [], LEAD_IN_S, []
    for line, clip in await _voiced_lines(db, shot.id):
        if clip is not None:
            asset = await db.get(Asset, clip.asset_id)
            clips.append((cursor, await storage.aget(asset.s3_key)))
            ids.append(clip.asset_id)
        cursor += (line.duration_s or estimate_line_s(line.text)) + GAP_S
    if not clips:
        return None, []
    total = max(shot.duration_s, cursor - GAP_S + 0.4)
    return await asyncio.to_thread(mix_at, clips, total), ids


def last_frame_png(video: bytes) -> bytes:
    """FR-006-03: останній кадр дубля → стартовий кадр наступного шоту."""
    with tempfile.TemporaryDirectory() as d:
        src, dst = Path(d) / "in.mp4", Path(d) / "last.png"
        src.write_bytes(video)
        subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-sseof", "-0.2", "-i",
                        str(src), "-frames:v", "1", "-update", "1", str(dst)],
                       capture_output=True, check=True, timeout=60)
        return dst.read_bytes()


async def _selected_take(db: AsyncSession, shot_id: int) -> Take | None:
    return await db.scalar(select(Take).where(Take.shot_id == shot_id,
                                              Take.status == "selected"))


async def _start_frame(db: AsyncSession, shot: Shot, prev: Shot | None, chain: bool
                       ) -> tuple[bytes, list[int], str]:
    """(кадр, id асетів-джерел, звідки). Ланцюжок — лише якщо в попереднього є обраний дубль."""
    if chain and prev is not None:
        take = await _selected_take(db, prev.id)
        if take and take.asset_id:
            video = await storage.aget((await db.get(Asset, take.asset_id)).s3_key)
            png = await asyncio.to_thread(last_frame_png, video)
            return png, [take.asset_id], f"останній кадр {prev.code}"
    frame = await selected_frame(db, shot.id)
    if frame is None:
        raise ValueError(f"{shot.code}: немає обраного кадру сторіборду")
    asset = await db.get(Asset, frame.asset_id)
    return await storage.aget(asset.s3_key), [frame.asset_id], "кадр сторіборду"


async def _run_one(db: AsyncSession, job: Job, take: Take, p: Planned, series: Series,
                   ep: Episode, prev: Shot | None) -> None:
    shot = p.shot
    if p.route == "C":
        render = await latest_render(db, ep.id)
        seg = (render.settings.get("segments") or {}).get(str(shot.id)) if render else None
        if not seg:
            raise ValueError("Немає сегмента аніматика — зберіть аніматик")
        take.asset_id, take.provider, take.model = seg, "ffmpeg", "animatic-kenburns"
        take.duration_s = shot.duration_s
        if await _selected_take(db, shot.id) is None:
            take.status = "selected"
        else:
            take.status = "done"
        return

    chain = bool(job.payload.get("chain"))
    frame, refs, origin = await _start_frame(db, shot, prev, chain)
    chars: list[Character] = list(shot.characters)  # уже завантажені episode_shots()
    if chain:  # FR-006-03: разом з еталонним портретом героя (у журналі походження)
        refs += [r.asset_id for r in await approved_refs(db, [c.id for c in chars], None, 2)]
    prompt = prompts.motion_prompt(series.style_preset, _motion(shot),
                                   [(c.name, c.personality_md) for c in chars])
    if p.route == "A":
        audio, clip_ids = await shot_audio(db, shot)
        result = await registry.get("lipsync").lipsync(frame, audio, prompt=prompt,
                                                       aspect=ep.aspect)
        refs += clip_ids
    else:
        result = await registry.get("video").image_to_video(
            frame, prompt, shot.duration_s, native_audio=bool(job.payload.get("native_audio")),
            model=p.model or None, seed=job.payload.get("seed"), aspect=ep.aspect,
            camera=shot.camera, negative_prompt=prompts.NEGATIVE_MOTION)
    asset = await store_result(
        db, key_prefix=f"episodes/{ep.id}/takes/{shot.code}_take{take.id}", kind="video",
        result=result, prompt=prompt, shot_id=shot.id, episode_id=ep.id, job_id=job.id,
        ref_asset_ids=refs,
    )
    take.asset_id, take.provider, take.model = asset.id, result.provider, result.model
    take.seed, take.duration_s, take.cost_usd = result.seed, result.duration_s or 0.0, result.cost_usd
    take.params = {**take.params, "start": origin, **{k: v for k, v in result.params.items()
                                                      if k != "negative_prompt"}}
    take.status = "done"


@handler("generation.shots")
async def generate(db: AsyncSession, job: Job) -> dict:
    """US-006-01/02: тест трьох шотів або генерація серії. Кожен дубль — свій статус."""
    ep = await db.get(Episode, job.episode_id)
    series = await db.get(Series, ep.series_id)
    planned = await plan(db, ep.id, job.payload)
    if not planned:
        return {"takes": 0, "done": 0, "failed": 0, "spent_usd": 0.0}
    takes = []
    for p in planned:  # спершу вся черга — UI одразу бачить, що буде згенеровано
        t = Take(shot_id=p.shot.id, job_id=job.id, branch=p.route, model=p.model,
                 status="queued", test_run=bool(job.payload.get("test_run")),
                 params={"note": p.note} if p.note else {})
        db.add(t)
        takes.append(t)
    await db.commit()

    all_shots = await episode_shots(db, ep.id)
    prev_of = {s.id: (all_shots[i - 1] if i else None) for i, s in enumerate(all_shots)}
    done = failed = 0
    spent = 0.0
    for i, (p, take) in enumerate(zip(planned, takes, strict=True)):
        take.status = "running"
        await db.commit()
        take_id, code = take.id, p.shot.code
        try:
            async with db.begin_nested():  # збій відкочує лише цей дубль
                await _run_one(db, job, take, p, series, ep, prev_of.get(p.shot.id))
            done += 1
            spent += take.cost_usd
        except Exception as e:  # FR-006-06: «поганий» результат не повторюємо — вирішує людина
            log.exception("Take %s (%s) failed", take_id, code)
            await db.refresh(take)
            take.status, take.error = "failed", str(e)[:1000] or e.__class__.__name__
            failed += 1
        job.progress = round(0.1 + 0.9 * (i + 1) / len(planned), 2)
        job.result = {"takes": len(planned), "done": done, "failed": failed,
                      "spent_usd": round(spent, 4)}
        await db.commit()
    await touch_stage(db, ep.id, Stage.GENERATION)
    await db.commit()
    return {"takes": len(planned), "done": done, "failed": failed, "spent_usd": round(spent, 4)}


async def select_take(db: AsyncSession, take: Take) -> None:
    """US-006-03: обрати дубль (інші обрані цього шоту → done)."""
    for t in (await db.scalars(select(Take).where(Take.shot_id == take.shot_id,
                                                  Take.status == "selected"))).all():
        t.status = "done"
    take.status = "selected"
    shot = await db.get(Shot, take.shot_id)
    await touch_stage(db, shot.episode_id, Stage.GENERATION)


async def reject_take(db: AsyncSession, take: Take) -> None:
    take.status = "rejected"
    shot = await db.get(Shot, take.shot_id)
    await touch_stage(db, shot.episode_id, Stage.GENERATION)


async def estimate(db: AsyncSession, episode_id: int, payload: dict) -> float:
    """FR-006-04: прогноз задачі генерації."""
    video, lipsync = registry.get("video"), registry.get("lipsync")
    total = 0.0
    for p in await plan(db, episode_id, payload):
        if p.route == "C":
            continue
        if p.route == "A":
            lines = await _voiced_lines(db, p.shot.id)
            audio_s = LEAD_IN_S + sum((ln.duration_s or estimate_line_s(ln.text)) + GAP_S
                                      for ln, _ in lines)
            total += lipsync.estimate_cost(max(audio_s, p.shot.duration_s))
        else:
            total += video.estimate_cost(p.shot.duration_s, model=p.model or None,
                                         native_audio=bool(payload.get("native_audio")))
    return round(total, 4)
