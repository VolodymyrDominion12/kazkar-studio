"""Spec 002: сценарій, таблиця шотів, вікова перевірка. Обробники Job і операції над шотами."""

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.series import touch_stage
from app.jobs import handler, record_cost
from app.models import Character, Episode, Job, Scene, ScriptVersion, Series, Shot
from app.pipeline.stages import Stage
from app.providers import registry
from app.schemas import AgeCheckOut, ShotDraft, ShotListOut
from app.script import prompts
from app.script.shotlist import estimate, fit_shots, shot_code, suggest_branch


async def load_episode(db: AsyncSession, episode_id: int) -> Episode | None:
    return await db.scalar(
        select(Episode).where(Episode.id == episode_id).options(
            selectinload(Episode.series).selectinload(Series.characters),
            selectinload(Episode.series).selectinload(Series.locations),
        )
    )


def series_context(series: Series) -> prompts.SeriesContext:
    return prompts.SeriesContext(
        title=series.title,
        style_preset=series.style_preset,
        audience_age=series.audience_age,
        world_bible_md=series.world_bible_md,
        characters=[(c.name, " ".join(x for x in (c.look_md, c.personality_md) if x))
                    for c in series.characters],
        locations=[(lo.name, lo.description_md) for lo in series.locations],
    )


async def latest_version(db: AsyncSession, episode_id: int) -> ScriptVersion | None:
    return await db.scalar(
        select(ScriptVersion).where(ScriptVersion.episode_id == episode_id)
        .order_by(ScriptVersion.id.desc()).limit(1)
    )


async def add_version(db: AsyncSession, episode_id: int, text_md: str, source: str,
                      idea: str = "") -> ScriptVersion:
    """FR-002-03: нова версія сценарію; етап «Сценарій» потребує повторного затвердження."""
    v = ScriptVersion(episode_id=episode_id, text_md=text_md, source=source, idea=idea)
    db.add(v)
    await touch_stage(db, episode_id, Stage.SCRIPT)
    await db.flush()
    return v


# --- Обробники задач -----------------------------------------------------------

async def _episode_for(db: AsyncSession, job: Job) -> Episode:
    ep = await load_episode(db, job.episode_id)
    if ep is None:
        raise LookupError("Серію не знайдено")
    return ep


@handler("script.generate")
async def generate_script(db: AsyncSession, job: Job) -> dict:
    """US-002-01: ідея → чернетка сценарію."""
    ep = await _episode_for(db, job)
    idea = job.payload.get("idea", "")
    llm = registry.get("llm")
    res = await llm.complete(
        prompts.script_system(series_context(ep.series), ep.target_duration_s),
        f"Ідея серії «{ep.title}»:\n{idea}",
    )
    record_cost(db, job, res)
    v = await add_version(db, ep.id, res.value.strip(), "llm", idea=idea)
    await db.commit()
    return {"script_version_id": v.id, "model": res.model, "cost_usd": res.cost_usd}


@handler("shotlist.generate")
async def generate_shotlist(db: AsyncSession, job: Job) -> dict:
    """US-002-03 / FR-002-01: сценарій → таблиця шотів."""
    ep = await _episode_for(db, job)
    vid = job.payload.get("script_version_id")
    v = await db.get(ScriptVersion, vid) if vid else await latest_version(db, ep.id)
    if v is None or v.episode_id != ep.id or not v.text_md.strip():
        raise ValueError("Немає сценарію для розбивки")
    llm = registry.get("llm")
    res = await llm.structured(
        prompts.shotlist_system(series_context(ep.series), ep.target_duration_s),
        v.text_md, ShotListOut,
    )
    record_cost(db, job, res)
    drafts = fit_shots(res.value.shots, ep.target_duration_s)
    n = await replace_shots(db, ep, drafts)
    await db.commit()
    return {"shots": n, "total_duration_s": sum(d.duration_s for d in drafts),
            "model": res.model, "cost_usd": res.cost_usd}


@handler("script.age_check")
async def age_check(db: AsyncSession, job: Job) -> dict:
    """FR-002-06: лише попередження, не блокує."""
    ep = await _episode_for(db, job)
    v = await db.get(ScriptVersion, job.payload["script_version_id"])
    if v is None or v.episode_id != ep.id:
        raise ValueError("Версію сценарію не знайдено")
    llm = registry.get("llm")
    res = await llm.structured(prompts.age_check_system(ep.series.audience_age), v.text_md,
                               AgeCheckOut)
    record_cost(db, job, res)
    v.age_check = res.value.model_dump()
    await db.commit()
    return {"script_version_id": v.id, **res.value.model_dump()}


# --- Таблиця шотів -----------------------------------------------------------------

async def replace_shots(db: AsyncSession, ep: Episode, drafts: list[ShotDraft]) -> int:
    """Повна заміна таблиці: сцени нумеруються за порядком появи, коди видаються наново."""
    await db.execute(delete(Shot).where(Shot.episode_id == ep.id))
    await db.execute(delete(Scene).where(Scene.episode_id == ep.id))
    chars = {c.name.casefold(): c for c in ep.series.characters}
    locs = {lo.name.casefold(): lo for lo in ep.series.locations}

    scenes: dict[int, Scene] = {}
    for order, d in enumerate(drafts):
        scene = scenes.get(d.scene)
        if scene is None:
            loc = locs.get(d.location.strip().casefold())
            scene = Scene(episode_id=ep.id, number=len(scenes) + 1, shot_seq=0,
                          location_id=loc.id if loc else None, summary="")
            db.add(scene)
            scenes[d.scene] = scene
            await db.flush()
        scene.shot_seq += 1
        db.add(Shot(
            episode_id=ep.id, scene_id=scene.id, code=shot_code(scene.number, scene.shot_seq),
            order=order, duration_s=d.duration_s, framing=d.framing, action=d.action,
            camera=d.camera, dialogue=d.dialogue, fixed_details=d.fixed_details,
            flex_details=d.flex_details, branch=suggest_branch(d.dialogue, d.camera),
            characters=[chars[n.casefold()] for n in d.characters if n.casefold() in chars],
        ))
    await touch_stage(db, ep.id, Stage.SHOTLIST)
    await db.flush()
    return len(drafts)


async def episode_shots(db: AsyncSession, episode_id: int) -> list[Shot]:
    q = (select(Shot).where(Shot.episode_id == episode_id).order_by(Shot.order, Shot.id)
         .options(selectinload(Shot.characters)))
    return list((await db.scalars(q)).all())


async def add_shot(db: AsyncSession, scene: Scene, **fields) -> Shot:
    """Новий шот у кінці сцени; код видається з лічильника сцени й більше не змінюється."""
    last = await db.scalar(select(func.max(Shot.order)).where(Shot.scene_id == scene.id))
    if last is None:  # порожня сцена — після всіх шотів попередніх сцен
        last = await db.scalar(
            select(func.max(Shot.order)).join(Scene, Shot.scene_id == Scene.id)
            .where(Scene.episode_id == scene.episode_id, Scene.number < scene.number)
        )
    pos = -1 if last is None else last
    # Зсуваємо наступні шоти, щоб звільнити місце
    for s in (await db.scalars(select(Shot).where(Shot.episode_id == scene.episode_id,
                                                  Shot.order > pos))).all():
        s.order += 1
    scene.shot_seq += 1
    shot = Shot(episode_id=scene.episode_id, scene_id=scene.id,
                code=shot_code(scene.number, scene.shot_seq), order=pos + 1, **fields)
    if "branch" not in fields:
        shot.branch = suggest_branch(shot.dialogue or "", shot.camera or "locked-off")
    db.add(shot)
    await touch_stage(db, scene.episode_id, Stage.SHOTLIST)
    await db.flush()
    return shot


async def reorder(db: AsyncSession, episode_id: int, shot_ids: list[int]) -> None:
    """Перенумерація змінює лише порядок; коди лишаються (FR-002-04)."""
    shots = {s.id: s for s in await episode_shots(db, episode_id)}
    if sorted(shot_ids) != sorted(shots):
        raise ValueError("Список має містити всі шоти серії рівно по одному разу")
    for i, sid in enumerate(shot_ids):
        shots[sid].order = i
    await touch_stage(db, episode_id, Stage.SHOTLIST)


async def characters_by_ids(db: AsyncSession, series_id: int, ids: list[int]) -> list[Character]:
    if not ids:
        return []
    found = (await db.scalars(select(Character).where(
        Character.id.in_(ids), Character.series_id == series_id))).all()
    if len(found) != len(set(ids)):
        raise ValueError("Персонаж не належить цьому серіалу")
    return list(found)


def shots_estimate(shots: list[Shot]) -> dict:
    price = registry.get("video").estimate_cost(1.0)
    return estimate(((s.duration_s, s.branch) for s in shots), price)
