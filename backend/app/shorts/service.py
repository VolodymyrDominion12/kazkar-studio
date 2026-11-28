"""Spec 008: Shorts — пропозиції з БД, задача рендера, свіжість і шлюзи."""

import asyncio
import hashlib
import json

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import storage
from app.api.series import touch_stage
from app.assembly import service as assembly
from app.config import get_settings
from app.jobs import handler
from app.ledger import store_result
from app.models import Asset, Episode, Job, Render, Series, Short, Shot
from app.pipeline.stages import Stage
from app.providers.base import ProviderResult
from app.shorts import render as sr
from app.shorts.suggest import ShotMeta, suggest
from app.storyboard.service import latest_render

YOUTUBE_MAX_S = 180.0  # ⚠️ YouTube: Shorts до 3 хв (з 15.10.2024) — перевіряйте правила
MIN_SHORT_S = 1.0
DEFAULT_ENDCARD = "Повна серія на каналі ▶"
STATIC_CAMERAS = {"", "locked-off", "static", "статична"}


def limits() -> tuple[float, float]:
    """FR-008-04: (мінімум для пропозицій, ліміт тривалості Short)."""
    s = get_settings()
    return float(s.shorts_min_s), min(float(s.shorts_max_s), YOUTUBE_MAX_S)


async def final_source(db: AsyncSession, ep: Episode) -> Render:
    final = await latest_render(db, ep.id, "final")
    if final is None or final.asset_id is None:
        raise ValueError("Спершу зробіть фінальний рендер серії (вкладка «Монтаж»)")
    return final


def window_problem(start: float, end: float, total: float) -> str | None:
    _, max_s = limits()
    if start < 0 or end <= start:
        return "Кінець фрагмента має бути пізніше за початок"
    if end > total + 0.05:
        return f"Фрагмент виходить за межі серії ({total:.1f} с)"
    if end - start < MIN_SHORT_S:
        return f"Фрагмент коротший за {MIN_SHORT_S:.0f} с"
    if end - start > max_s + 0.01:
        return f"Shorts — не довше {max_s:.0f} с (зараз {end - start:.1f} с)"
    return None


# --- Пропозиції (US-008-01) ----------------------------------------------------------------

async def shot_meta(db: AsyncSession, episode_id: int) -> dict[int, ShotMeta]:
    rows = (await db.execute(select(Shot.id, Shot.favorite, Shot.camera)
                             .where(Shot.episode_id == episode_id))).all()
    return {sid: ShotMeta(bool(fav), (cam or "").strip().lower() not in STATIC_CAMERAS)
            for sid, fav, cam in rows}


async def suggest_for(db: AsyncSession, ep: Episode) -> list[Short]:
    """Замінити попередні невідрендерені пропозиції новими 3–5 фрагментами."""
    await final_source(db, ep)
    _, _, r = await assembly.current(db, ep)
    min_s, max_s = limits()
    cands = suggest(r, await shot_meta(db, ep.id), min_s, max_s)
    await db.execute(delete(Short).where(Short.episode_id == ep.id, Short.source == "suggested",
                                         Short.asset_id.is_(None)))
    out = []
    for c in cands:
        s = Short(episode_id=ep.id, title=c.title, start_s=c.start, end_s=c.end,
                  crop=[{"t": 0.0, "x": 0.5}], subtitles=True, endcard_text=DEFAULT_ENDCARD,
                  endcard_s=3.0, related_episode_id=ep.id, related_video="",
                  source="suggested", score=c.score, reason=c.reason, rendered={})
        db.add(s)
        out.append(s)
    await db.flush()
    return out


async def whole_episode_short(db: AsyncSession, ep: Episode) -> Short:
    """US-008-03: серіал «тільки Shorts» — сама серія і є Short (без кропу й плашки)."""
    final = await final_source(db, ep)
    existing = await db.scalar(select(Short).where(Short.episode_id == ep.id,
                                                   Short.source == "whole"))
    if existing:
        existing.end_s = final.duration_s
        return existing
    s = Short(episode_id=ep.id, title=ep.title, start_s=0.0, end_s=final.duration_s,
              crop=[], subtitles=True, endcard_text="", endcard_s=0.0, related_video="",
              source="whole", reason="уся серія (серіал «тільки Shorts»)", rendered={})
    db.add(s)
    await db.flush()
    return s


# --- Свіжість ----------------------------------------------------------------------------------

def fingerprint(short: Short, final_asset_id: int, style: dict) -> str:
    data = {"final": final_asset_id, "start": round(short.start_s, 3),
            "end": round(short.end_s, 3), "crop": short.crop, "subtitles": short.subtitles,
            "endcard": [short.endcard_text, short.endcard_s], "style": style or {}}
    return hashlib.sha1(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


async def short_status(db: AsyncSession, short: Short) -> str:
    """not_rendered | fresh | stale."""
    if short.asset_id is None:
        return "not_rendered"
    ep = await db.get(Episode, short.episode_id)
    series = await db.get(Series, ep.series_id)
    final = await latest_render(db, ep.id, "final")
    if final is None or final.asset_id is None:
        return "stale"
    fresh = short.rendered.get("fingerprint") == fingerprint(short, final.asset_id,
                                                             series.subtitle_style)
    return "fresh" if fresh else "stale"


async def shorts_problem(db: AsyncSession, ep: Episode) -> str | None:
    """Ст. 5: етап Shorts — лише зі свіжими відрендереними Shorts у межах ліміту."""
    shorts = (await db.scalars(select(Short).where(Short.episode_id == ep.id))).all()
    rendered = [s for s in shorts if s.asset_id]
    if not rendered:
        return "Немає жодного відрендереного Short"
    _, max_s = limits()
    for s in rendered:
        if await short_status(db, s) != "fresh":
            return f"Short «{s.title}» застарів — відрендеріть знову"
        if (s.rendered.get("duration_s") or 0) > max_s + 0.05:
            return f"Short «{s.title}» довший за {max_s:.0f} с"
    return None


async def format_problem(db: AsyncSession, ep: Episode) -> str | None:
    """FR-008-04 для серіалу «тільки Shorts»: фінал серії не довший за ліміт."""
    series = await db.get(Series, ep.series_id)
    if series.format != "shorts":
        return None
    final = await latest_render(db, ep.id, "final")
    _, max_s = limits()
    if final and final.duration_s > max_s + 0.05:
        return (f"Серіал «тільки Shorts»: серія триває {final.duration_s:.1f} с, "
                f"а Shorts — не довше {max_s:.0f} с")
    return None


# --- Задача рендера (US-008-02) ------------------------------------------------------------

@handler("shorts.render")
async def render_short(db: AsyncSession, job: Job) -> dict:
    short = await db.get(Short, job.payload["short_id"])
    if short is None:
        raise ValueError("Short не знайдено")
    ep = await db.get(Episode, short.episode_id)
    series = await db.get(Series, ep.series_id)
    problem = await assembly.final_problem(db, ep)
    if problem:
        raise ValueError(problem)
    final = await final_source(db, ep)
    problem = window_problem(short.start_s, short.end_s, final.duration_s)
    if problem:
        raise ValueError(problem)
    _, _, r = await assembly.current(db, ep)
    duration = short.end_s - short.start_s
    cues = sr.window_cues(r.subtitles, short.start_s, short.end_s) if short.subtitles else []
    ass = (sr.ass_document(cues, duration, series.subtitle_style, short.endcard_text,
                           short.endcard_s)
           if cues or (short.endcard_text.strip() and short.endcard_s > 0) else None)
    source = await storage.aget((await db.get(Asset, final.asset_id)).s3_key)
    job.progress = 0.2
    await db.commit()
    out = await asyncio.to_thread(sr.render_short, source, short.start_s, short.end_s,
                                  short.crop, ass)
    res = ProviderResult(data=out.video, mime="video/mp4", provider="ffmpeg",
                         model="short-1080x1920", license="derived", commercial_ok=True,
                         duration_s=out.duration_s,
                         params={"start_s": short.start_s, "end_s": short.end_s,
                                 "crop": short.crop, "subtitles": len(cues),
                                 "endcard": short.endcard_text, "cropped": out.cropped,
                                 "loudnorm_lufs": sr.TARGET_LUFS})
    asset = await store_result(db, key_prefix=f"episodes/{ep.id}/shorts/short{short.id}_{job.id}",
                               kind="video", result=res, prompt=short.title, episode_id=ep.id,
                               job_id=job.id, ref_asset_ids=[final.asset_id])
    short.asset_id = asset.id
    short.rendered = {"fingerprint": fingerprint(short, final.asset_id, series.subtitle_style),
                      "duration_s": out.duration_s, "cropped": out.cropped,
                      "final_asset_id": final.asset_id, "subtitles": len(cues),
                      "loudness": out.loudness}
    await touch_stage(db, ep.id, Stage.SHORTS)
    await db.commit()
    return {"short_id": short.id, "asset_id": asset.id, "duration_s": out.duration_s,
            "cropped": out.cropped, "subtitles": len(cues)}
