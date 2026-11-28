"""Єдиний інтерфейс (Jinja2 + HTMX). Сторінки беруть дані з тих самих моделей, що й REST API."""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.series import load_statuses, save_statuses, stages_out
from app.db import get_session
from app.models import Episode, Series
from app.pipeline import stages as pl

templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))
router = APIRouter(include_in_schema=False)

STYLE_PRESETS_UA = {
    "storybook_2d": "Книжкова 2D-ілюстрація",
    "claymation": "Пластилін / stop-motion",
    "cutout": "Паперова аплікація",
    "anime": "Аніме",
}

STATUS_TITLES_UA = {
    pl.Status.NOT_STARTED: "не розпочато",
    pl.Status.DRAFT: "чернетка",
    pl.Status.REVIEW: "на перевірці",
    pl.Status.APPROVED: "затверджено",
}


def _render(request: Request, name: str, ctx: dict):
    return templates.TemplateResponse(
        request, name,
        {"styles": STYLE_PRESETS_UA, "status_titles": STATUS_TITLES_UA, **ctx},
    )


@router.get("/")
async def home(request: Request, db: AsyncSession = Depends(get_session)):
    series = (
        await db.scalars(
            select(Series)
            .options(selectinload(Series.episodes).selectinload(Episode.stages))
            .order_by(Series.id.desc())
        )
    ).all()
    statuses = {
        ep.id: {row.stage: row.status for row in ep.stages}
        for s in series for ep in s.episodes
    }
    return _render(request, "index.html", {
        "series": series, "statuses": statuses,
        "stage_order": pl.ORDER, "titles": pl.STAGE_TITLES_UA,
    })


@router.get("/series/{series_id}")
async def series_page(series_id: int, request: Request, db: AsyncSession = Depends(get_session)):
    """T6: «Біблія серіалу» — світ, персонажі, локації, серії."""
    s = await db.scalar(
        select(Series)
        .where(Series.id == series_id)
        .options(
            selectinload(Series.characters),
            selectinload(Series.locations),
            selectinload(Series.episodes),
        )
    )
    if not s:
        raise HTTPException(404, "Серіал не знайдено")
    return _render(request, "series.html", {"s": s})


async def _episode_or_404(db: AsyncSession, episode_id: int) -> Episode:
    ep = await db.scalar(
        select(Episode).where(Episode.id == episode_id).options(selectinload(Episode.series))
    )
    if not ep:
        raise HTTPException(404, "Серію не знайдено")
    return ep


@router.get("/episodes/{episode_id}")
async def episode_page(episode_id: int, request: Request, db: AsyncSession = Depends(get_session)):
    """T7: сторінка серії з канбаном етапів."""
    ep = await _episode_or_404(db, episode_id)
    stages = stages_out(await load_statuses(db, episode_id))
    return _render(request, "episode.html", {"ep": ep, "stages": stages, "error": None})


@router.post("/episodes/{episode_id}/stages/{stage}/{action}")
async def episode_stage_action(
    episode_id: int, stage: pl.Stage, action: str, request: Request,
    db: AsyncSession = Depends(get_session),
):
    """HTMX: затвердити / повернути етап і перемалювати канбан (FR-001-03, FR-001-04)."""
    if action not in ("approve", "reopen"):
        raise HTTPException(404)
    ep = await _episode_or_404(db, episode_id)
    statuses = await load_statuses(db, episode_id)
    error = None
    try:
        statuses = pl.approve(stage, statuses) if action == "approve" else pl.reopen(stage, statuses)
        await save_statuses(db, episode_id, statuses)
    except pl.GateError as e:
        error = str(e)
    return _render(request, "_kanban.html", {"ep": ep, "stages": stages_out(statuses), "error": error})
