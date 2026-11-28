"""Spec 010: ліміти (FR-010-04), прогноз задачі, агрегати (FR-010-03), множник дублів (FR-010-05)."""

from collections import defaultdict
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import (
    AudioClip,
    BudgetSettings,
    CostEntry,
    Episode,
    Frame,
    Line,
    Provenance,
    ReferenceImage,
    Render,
    ScriptVersion,
    Shot,
    VoiceCast,
)
from app.providers import registry

DEFAULT_TAKE_MULTIPLIER = 2.0


# --- Ліміти -------------------------------------------------------------------------

async def limits(db: AsyncSession) -> BudgetSettings:
    row = await db.get(BudgetSettings, 1)
    if row is None:
        s = get_settings()
        row = BudgetSettings(id=1, monthly_limit_usd=s.monthly_budget_usd,
                             episode_limit_usd=s.episode_budget_usd)
        db.add(row)
        await db.flush()
    return row


def month_range(month: str | None = None) -> tuple[datetime, datetime]:
    """'2026-11' → [1 листопада, 1 грудня) у UTC, без tzinfo (так зберігає БД)."""
    if month:
        year, mon = (int(x) for x in month.split("-"))
    else:
        now = datetime.now(UTC)
        year, mon = now.year, now.month
    start = datetime(year, mon, 1)
    end = datetime(year + (mon == 12), mon % 12 + 1, 1)
    return start, end


async def spent(db: AsyncSession, start: datetime | None = None, end: datetime | None = None,
                episode_id: int | None = None) -> float:
    q = select(func.coalesce(func.sum(CostEntry.amount_usd), 0.0))
    if start is not None:
        q = q.where(CostEntry.created_at >= start, CostEntry.created_at < end)
    if episode_id is not None:
        q = q.where(CostEntry.episode_id == episode_id)
    return round(float(await db.scalar(q) or 0.0), 4)


# --- Прогноз задачі ---------------------------------------------------------------------

def _llm_cost(input_chars: int, output_tokens: int) -> float:
    llm = registry.get("llm")
    if llm.name != "anthropic":
        return 0.0
    from app.providers.anthropic_llm import PRICES_PER_MTOK

    price_in, price_out = PRICES_PER_MTOK.get(llm.model, PRICES_PER_MTOK["claude-opus-5-5"])
    tokens_in = 1500 + input_chars / 3  # системний промпт + текст (≈ 3 символи на токен)
    return (tokens_in * price_in + output_tokens * price_out) / 1_000_000


def _image_price(with_refs: bool) -> float:
    img = registry.get("image")
    if img.name != "fal":
        return 0.0
    s = get_settings()
    return s.fal_edit_usd_per_image if with_refs else s.fal_t2i_usd_per_mp * 1.0


async def _tts_cost(db: AsyncSession, lines: list[Line]) -> float:
    s = get_settings()
    default = registry.get("tts").name
    total_chars = 0
    for ln in lines:
        cast = (await db.scalar(select(VoiceCast).where(VoiceCast.character_id == ln.character_id))
                if ln.character_id else None)
        provider = cast.provider if cast and cast.provider else default
        if provider == "elevenlabs":
            total_chars += len(ln.text)
    return total_chars / 1000 * s.elevenlabs_usd_per_1k_chars


async def _has_approved(db: AsyncSession, **owner) -> bool:
    col = ReferenceImage.character_id if "character_id" in owner else ReferenceImage.location_id
    value = next(iter(owner.values()))
    return bool(await db.scalar(select(func.count()).where(
        col == value, ReferenceImage.approved.is_(True))))


async def estimate_job(db: AsyncSession, kind: str, episode_id: int | None,
                       payload: dict) -> float:
    """Скільки коштуватиме задача за поточними провайдерами (Fake → $0)."""
    p = payload
    match kind:
        case "script.generate":
            cost = _llm_cost(len(p.get("idea", "")), 3000)
        case "shotlist.generate" | "script.age_check":
            v = (await db.get(ScriptVersion, p["script_version_id"])
                 if p.get("script_version_id") else
                 await db.scalar(select(ScriptVersion).where(ScriptVersion.episode_id == episode_id)
                                 .order_by(ScriptVersion.id.desc()).limit(1)))
            chars = len(v.text_md) if v else 0
            cost = _llm_cost(chars, 4000 if kind == "shotlist.generate" else 600)
        case "voice.synthesize_episode":
            lines = (await db.scalars(select(Line).join(Shot, Line.shot_id == Shot.id)
                                      .where(Shot.episode_id == episode_id))).all()
            cost = await _tts_cost(db, list(lines))
        case "voice.synthesize_line":
            line = await db.get(Line, p["line_id"])
            cost = await _tts_cost(db, [line] if line else [])
        case "assets.portrait":
            refs = await _has_approved(db, character_id=p["character_id"])
            cost = p.get("variants", 4) * _image_price(refs)
        case "assets.turnaround":
            cost = p.get("count", 10) * _image_price(True)
        case "assets.location":
            refs = await _has_approved(db, location_id=p["location_id"])
            cost = p.get("variants", 4) * _image_price(refs)
        case "storyboard.frames":
            n = len(p.get("shot_ids") or []) or await db.scalar(
                select(func.count()).select_from(Shot).where(Shot.episode_id == episode_id))
            cost = n * p.get("variants", 3) * _image_price(True)
        case "storyboard.edit":
            cost = _image_price(True)
        case "generation.shots":  # FR-006-04
            from app.generation.service import estimate as generation_estimate

            cost = await generation_estimate(db, episode_id, p)
        case "assembly.music":  # spec 007
            cost = registry.get("music").estimate_cost(float(p.get("duration_s") or 60))
        case "assembly.sfx":
            cost = registry.get("sfx").estimate_cost(float(p.get("duration_s") or 5))
        case "assembly.post":
            from app.assembly.service import post_estimate, post_targets

            cost = post_estimate(await post_targets(db, episode_id, p.get("take_ids")), p)
        case "publish.suggest":  # spec 009
            cost = _llm_cost(6000, 1200)
        case "publish.thumbnail":
            cost = _image_price(True)
        case _:
            cost = 0.0  # рендери FFmpeg, обробка власних файлів
    return round(cost, 4)


async def check(db: AsyncSession, kind: str, episode_id: int | None,
                payload: dict) -> tuple[float, str | None]:
    """FR-010-04: (прогноз, причина зупинки або None)."""
    estimate = await estimate_job(db, kind, episode_id, payload)
    if estimate <= 0:
        return estimate, None
    lim = await limits(db)
    month = await spent(db, *month_range())
    if month + estimate > lim.monthly_limit_usd:
        return estimate, (f"Перевищить місячний ліміт: витрачено ${month:.2f} + прогноз "
                          f"${estimate:.2f} > ${lim.monthly_limit_usd:.2f}")
    if episode_id is not None:
        ep_spent = await spent(db, episode_id=episode_id)
        if ep_spent + estimate > lim.episode_limit_usd:
            return estimate, (f"Перевищить ліміт серії: витрачено ${ep_spent:.2f} + прогноз "
                              f"${estimate:.2f} > ${lim.episode_limit_usd:.2f}")
    return estimate, None


# --- Агрегати ------------------------------------------------------------------------

async def episode_duration(db: AsyncSession, episode_id: int) -> float:
    """Хронометраж для «вартості готової хвилини»: final → animatic → сума шотів."""
    for kind in ("final", "animatic"):
        r = await db.scalar(select(Render).where(Render.episode_id == episode_id,
                                                 Render.kind == kind)
                            .order_by(Render.id.desc()).limit(1))
        if r and r.duration_s:
            return r.duration_s
    total = await db.scalar(select(func.coalesce(func.sum(Shot.duration_s), 0.0))
                            .where(Shot.episode_id == episode_id))
    return float(total or 0.0)


def cost_per_minute(spent_usd: float, duration_s: float) -> float | None:
    return round(spent_usd / (duration_s / 60), 2) if duration_s > 0 else None


async def summary(db: AsyncSession, month: str | None = None) -> dict:
    start, end = month_range(month)
    lim = await limits(db)
    rows = (await db.execute(
        select(CostEntry.provider, func.sum(CostEntry.amount_usd), func.count())
        .where(CostEntry.created_at >= start, CostEntry.created_at < end)
        .group_by(CostEntry.provider))).all()
    by_provider = sorted(({"provider": p, "usd": round(float(u or 0), 4), "calls": n}
                          for p, u, n in rows), key=lambda x: -x["usd"])
    episodes = []
    for ep in (await db.scalars(select(Episode).order_by(Episode.series_id, Episode.number))).all():
        total = await spent(db, episode_id=ep.id)
        duration = await episode_duration(db, ep.id)
        episodes.append({
            "episode_id": ep.id, "series_id": ep.series_id, "number": ep.number,
            "title": ep.title, "spent_usd": total, "duration_s": round(duration, 1),
            "cost_per_minute_usd": cost_per_minute(total, duration),
            "limit_usd": lim.episode_limit_usd,
        })
    month_total = await spent(db, start, end)
    return {
        "month": start.strftime("%Y-%m"), "spent_usd": month_total,
        "monthly_limit_usd": lim.monthly_limit_usd, "episode_limit_usd": lim.episode_limit_usd,
        "remaining_usd": round(lim.monthly_limit_usd - month_total, 2),
        "by_provider": by_provider, "episodes": episodes,
    }


# --- Множник дублів -------------------------------------------------------------------

async def take_multipliers(db: AsyncSession) -> dict[str, dict[str, float]]:
    """FR-010-05: дублі / обрані, окремо за моделлю (кадри сторіборду й озвучка)."""
    out: dict[str, dict[str, float]] = {}
    for domain, model_cls, owner_col in (("frames", Frame, Frame.shot_id),
                                         ("voice", AudioClip, AudioClip.line_id)):
        rows = (await db.execute(
            select(Provenance.model, owner_col, model_cls.selected)
            .join(Provenance, Provenance.asset_id == model_cls.asset_id))).all()
        takes: dict[str, int] = defaultdict(int)
        chosen: dict[str, set] = defaultdict(set)
        for model, owner, selected in rows:
            takes[model] += 1
            if selected:
                chosen[model].add(owner)
        out[domain] = {m: round(takes[m] / len(chosen[m]), 2) for m in takes if chosen[m]}
    return out


async def video_take_multiplier(db: AsyncSession, model: str) -> float:
    """Для прогнозу відеогенерації (spec 006): історія моделі або 2.0 за замовчуванням."""
    return (await take_multipliers(db)).get("video", {}).get(model, DEFAULT_TAKE_MULTIPLIER)
