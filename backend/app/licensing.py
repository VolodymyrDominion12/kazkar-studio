"""Spec 010: license_check (FR-010-07) і журнал серії (FR-010-08).

Асети серії = граф походження від останнього рендера, обраних кадрів, обраних дублів
(через Provenance.ref_asset_ids — рекурсивно, до референсів біблії).
"""

import csv
import io
from dataclasses import asdict, dataclass

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Asset,
    AudioClip,
    CostEntry,
    Frame,
    Line,
    Provenance,
    ProviderAccount,
    Publication,
    Render,
    Short,
    Shot,
    Take,
)

PLACEHOLDER_PROVIDERS = {"fake"}


@dataclass
class Issue:
    asset_id: int
    kind: str
    provider: str
    model: str
    license: str
    shot_code: str
    severity: str  # error — блокує публікацію; warning — лише попередження
    reason: str


async def roots(db: AsyncSession, episode_id: int) -> set[int]:
    """Асети, що безпосередньо йдуть у серію."""
    ids: set[int] = set()
    for kind in ("final", "animatic"):
        r = await db.scalar(select(Render).where(Render.episode_id == episode_id,
                                                 Render.kind == kind)
                            .order_by(Render.id.desc()).limit(1))
        if r and r.asset_id:
            ids.add(r.asset_id)
            ids.update(v for v in (r.settings.get("segments") or {}).values())
            break
    for take_asset, post_asset in (await db.execute(  # spec 006/007: обрані дублі та їхня пост
            select(Take.asset_id, Take.post_asset_id).join(Shot, Take.shot_id == Shot.id)
            .where(Shot.episode_id == episode_id, Take.status == "selected"))).all():
        ids.update(x for x in (take_asset, post_asset) if x)
    ids.update((await db.scalars(select(Publication.thumbnail_asset_id).where(  # spec 009
        Publication.episode_id == episode_id,
        Publication.thumbnail_asset_id.is_not(None)))).all())
    ids.update((await db.scalars(select(Short.asset_id).where(  # spec 008
        Short.episode_id == episode_id, Short.asset_id.is_not(None)))).all())
    ids.update((await db.scalars(select(Frame.asset_id).join(Shot, Frame.shot_id == Shot.id)
                                 .where(Shot.episode_id == episode_id,
                                        Frame.selected.is_(True)))).all())
    ids.update((await db.scalars(
        select(AudioClip.asset_id).join(Line, AudioClip.line_id == Line.id)
        .join(Shot, Line.shot_id == Shot.id)
        .where(Shot.episode_id == episode_id, AudioClip.selected.is_(True)))).all())
    return ids


async def closure(db: AsyncSession, start: set[int]) -> dict[int, Provenance | None]:
    """Обхід графа ref_asset_ids (BFS, захист від циклів)."""
    seen: dict[int, Provenance | None] = {}
    frontier = set(start)
    while frontier:
        provs = {p.asset_id: p for p in (await db.scalars(
            select(Provenance).where(Provenance.asset_id.in_(frontier)))).all()}
        nxt: set[int] = set()
        for aid in frontier:
            p = provs.get(aid)
            seen[aid] = p
            if p:
                nxt.update(int(x) for x in (p.ref_asset_ids or []) if int(x) not in seen)
        frontier = nxt - set(seen)
    return seen


async def _shot_codes(db: AsyncSession, provs: list[Provenance]) -> dict[int, str]:
    ids = {p.shot_id for p in provs if p and p.shot_id}
    if not ids:
        return {}
    return dict((await db.execute(select(Shot.id, Shot.code).where(Shot.id.in_(ids)))).all())


async def license_check(db: AsyncSession, episode_id: int) -> list[Issue]:
    """FR-010-07: проблемні асети серії (error блокує публікацію, ст. 6)."""
    graph = await closure(db, await roots(db, episode_id))
    accounts = {a.provider: a for a in (await db.scalars(select(ProviderAccount))).all()}
    assets = {a.id: a for a in (await db.scalars(select(Asset).where(
        Asset.id.in_(graph)))).all()} if graph else {}
    codes = await _shot_codes(db, [p for p in graph.values() if p])
    issues = []
    for aid, p in sorted(graph.items()):
        kind = assets[aid].kind if aid in assets else "?"
        if p is None:
            issues.append(Issue(aid, kind, "", "", "", "", "error",
                                "Немає журналу походження — права неможливо підтвердити"))
            continue
        code = codes.get(p.shot_id, "") if p.shot_id else ""

        def add(severity: str, reason: str, p=p, kind=kind, code=code, aid=aid) -> None:
            issues.append(Issue(aid, kind, p.provider, p.model, p.license, code, severity,
                                reason))

        acc = accounts.get(p.provider)
        if p.provider in PLACEHOLDER_PROVIDERS:
            add("error", "Тестовий плейсхолдер (Fake) — замініть справжньою генерацією")
        elif not p.commercial_ok:
            add("error", f"Некомерційна ліцензія «{p.license}»")
        elif acc is not None and not acc.commercial_ok and (not p.plan or p.plan == acc.plan):
            add("error", f"Тариф «{acc.plan or '—'}» у {acc.title} не дозволяє комерційне "
                         "використання")
        if acc is not None and acc.territory_restrictions:
            add("warning", "Територіальні обмеження: " + ", ".join(acc.territory_restrictions))
    return issues


def blocking(issues: list[Issue]) -> list[Issue]:
    return [i for i in issues if i.severity == "error"]


CSV_COLUMNS = ["asset_id", "created_at", "kind", "shot_code", "provider", "model", "plan",
               "license", "commercial_ok", "seed", "cost_usd", "prompt", "negative_prompt",
               "ref_asset_ids", "s3_key"]


async def provenance_csv(db: AsyncSession, episode_id: int) -> str:
    """FR-010-08: журнал серії (UTF-8 з BOM для Excel)."""
    graph = await closure(db, await roots(db, episode_id))
    shot_ids = (await db.scalars(select(Shot.id).where(Shot.episode_id == episode_id))).all()
    by_episode = Provenance.asset_id.in_(select(CostEntry.asset_id).where(
        CostEntry.episode_id == episode_id, CostEntry.asset_id.is_not(None)))
    cond = or_(Provenance.shot_id.in_(shot_ids), by_episode) if shot_ids else by_episode
    extra = (await db.scalars(select(Provenance.asset_id).where(cond))).all()
    graph.update(await closure(db, set(extra) - set(graph)))
    provs = {aid: p for aid, p in graph.items()}
    assets = {a.id: a for a in (await db.scalars(select(Asset).where(
        Asset.id.in_(provs)))).all()} if provs else {}
    costs: dict[int, float] = {}
    for aid, usd in (await db.execute(select(CostEntry.asset_id, CostEntry.amount_usd)
                                      .where(CostEntry.asset_id.in_(provs)))).all():
        costs[aid] = costs.get(aid, 0.0) + usd
    codes = await _shot_codes(db, [p for p in provs.values() if p])

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_COLUMNS)
    for aid in sorted(provs):
        p, a = provs[aid], assets.get(aid)
        w.writerow([
            aid, (p.created_at.isoformat() if p and p.created_at else ""),
            a.kind if a else "", codes.get(p.shot_id, "") if p and p.shot_id else "",
            p.provider if p else "", p.model if p else "", p.plan if p else "",
            p.license if p else "", (p.commercial_ok if p else ""), p.seed if p else "",
            round(costs.get(aid, 0.0), 6), p.prompt if p else "", p.negative_prompt if p else "",
            " ".join(map(str, p.ref_asset_ids)) if p else "", a.s3_key if a else "",
        ])
    return "﻿" + buf.getvalue()


def issues_as_dicts(issues: list[Issue]) -> list[dict]:
    return [asdict(i) for i in issues]
