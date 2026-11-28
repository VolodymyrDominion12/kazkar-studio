"""Spec 010: REST бюджету, підтвердження витрат, акаунтів провайдерів, ліцензій і журналу."""

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import budget, jobs, licensing
from app.db import get_session
from app.models import Episode, Job, ProviderAccount
from app.schemas import (
    JobOut,
    LicenseCheckOut,
    LicenseIssueOut,
    LimitsIn,
    ProviderAccountOut,
    ProviderAccountPatch,
)

router = APIRouter(prefix="/api/v1", tags=["ledger"])


@router.get("/budget")
async def budget_summary(month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
                         db: AsyncSession = Depends(get_session)) -> dict:
    """FR-010-03: витрати за місяць, провайдером, серією; вартість готової хвилини."""
    out = await budget.summary(db, month)
    await db.commit()  # limits() міг створити рядок налаштувань
    return out


@router.put("/budget/limits")
async def set_limits(data: LimitsIn, db: AsyncSession = Depends(get_session)) -> dict:
    """FR-010-04."""
    row = await budget.limits(db)
    row.monthly_limit_usd, row.episode_limit_usd = data.monthly_limit_usd, data.episode_limit_usd
    await db.commit()
    return data.model_dump()


@router.get("/budget/take-multipliers")
async def take_multipliers(db: AsyncSession = Depends(get_session)) -> dict:
    """FR-010-05."""
    return await budget.take_multipliers(db)


@router.get("/episodes/{episode_id}/budget")
async def episode_budget(episode_id: int, db: AsyncSession = Depends(get_session)) -> dict:
    if not await db.get(Episode, episode_id):
        raise HTTPException(404, "Серію не знайдено")
    lim = await budget.limits(db)
    spent = await budget.spent(db, episode_id=episode_id)
    duration = await budget.episode_duration(db, episode_id)
    await db.commit()
    return {"spent_usd": spent, "limit_usd": lim.episode_limit_usd,
            "remaining_usd": round(lim.episode_limit_usd - spent, 2),
            "duration_s": round(duration, 1),
            "cost_per_minute_usd": budget.cost_per_minute(spent, duration)}


# --- Підтвердження витрат ------------------------------------------------------------

async def _pending(db: AsyncSession, job_id: int) -> Job:
    job = await db.get(Job, job_id)
    if not job:
        raise HTTPException(404, "Задачу не знайдено")
    if job.status != "needs_confirmation":
        raise HTTPException(409, "Задача не очікує підтвердження")
    return job


@router.post("/jobs/{job_id}/confirm", response_model=JobOut, tags=["jobs"])
async def confirm_job(job_id: int, db: AsyncSession = Depends(get_session),
                      runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """FR-010-04: автор свідомо дозволяє витрату понад ліміт."""
    job = await _pending(db, job_id)
    job.status, job.result = "queued", {}
    job.payload = {**job.payload, "confirmed_over_limit": True}
    await db.commit()
    await runner.submit(job.id)
    await db.refresh(job)
    return job


@router.post("/jobs/{job_id}/cancel", response_model=JobOut, tags=["jobs"])
async def cancel_job(job_id: int, db: AsyncSession = Depends(get_session)):
    job = await _pending(db, job_id)
    job.status = "cancelled"
    await db.commit()
    return job


@router.get("/jobs", response_model=list[JobOut], tags=["jobs"])
async def list_jobs(status: str | None = None, limit: int = Query(default=50, le=200),
                    db: AsyncSession = Depends(get_session)):
    q = select(Job).order_by(Job.id.desc()).limit(limit)
    if status:
        q = q.where(Job.status == status)
    return (await db.scalars(q)).all()


# --- Акаунти провайдерів ------------------------------------------------------------------

@router.get("/provider-accounts", response_model=list[ProviderAccountOut])
async def list_accounts(db: AsyncSession = Depends(get_session)):
    """FR-010-06."""
    return (await db.scalars(select(ProviderAccount).order_by(ProviderAccount.kind,
                                                              ProviderAccount.provider))).all()


@router.patch("/provider-accounts/{account_id}", response_model=ProviderAccountOut)
async def patch_account(account_id: int, data: ProviderAccountPatch,
                        db: AsyncSession = Depends(get_session)):
    acc = await db.get(ProviderAccount, account_id)
    if not acc:
        raise HTTPException(404, "Акаунт не знайдено")
    for k, v in data.model_dump(exclude_unset=True).items():
        if v is not None:
            setattr(acc, k, v)
    await db.commit()
    return acc


# --- Ліцензії та журнал -------------------------------------------------------------------

@router.get("/episodes/{episode_id}/license-check", response_model=LicenseCheckOut)
async def license_check(episode_id: int, db: AsyncSession = Depends(get_session)):
    """FR-010-07: помилки блокують затвердження етапу «Публікація»."""
    if not await db.get(Episode, episode_id):
        raise HTTPException(404, "Серію не знайдено")
    issues = await licensing.license_check(db, episode_id)
    errors = len(licensing.blocking(issues))
    return LicenseCheckOut(ok=errors == 0, errors=errors, warnings=len(issues) - errors,
                           issues=[LicenseIssueOut(**d)
                                   for d in licensing.issues_as_dicts(issues)])


@router.get("/episodes/{episode_id}/provenance.csv")
async def provenance_csv(episode_id: int, db: AsyncSession = Depends(get_session)):
    """FR-010-08."""
    ep = await db.get(Episode, episode_id)
    if not ep:
        raise HTTPException(404, "Серію не знайдено")
    return Response(
        content=await licensing.provenance_csv(db, episode_id),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition":
                 f'attachment; filename="episode_{ep.number:02d}_provenance.csv"'},
    )
