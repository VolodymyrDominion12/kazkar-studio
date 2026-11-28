"""Журнал генерацій (Конституція ст. 4, spec 010): файл → MinIO, Asset + Provenance + CostEntry."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import storage
from app.models import Asset, CostEntry, Provenance, ProviderAccount
from app.providers.base import ProviderResult

EXT = {"audio/wav": "wav", "audio/mpeg": "mp3", "image/png": "png", "image/jpeg": "jpg",
       "image/webp": "webp", "video/mp4": "mp4", "audio/mp4": "m4a", "audio/x-m4a": "m4a",
       "audio/ogg": "ogg", "audio/flac": "flac", "application/zip": "zip", "text/plain": "txt",
       "video/quicktime": "mov", "video/webm": "webm"}


async def plan_of(db: AsyncSession, result: ProviderResult) -> str:
    """FR-010-02: тариф — з відповіді адаптера, інакше з ProviderAccount."""
    if result.params.get("plan"):
        return str(result.params["plan"])
    acc = await db.scalar(select(ProviderAccount).where(ProviderAccount.provider == result.provider))
    return acc.plan if acc else ""


async def store_result(
    db: AsyncSession, *, key_prefix: str, kind: str, result: ProviderResult, prompt: str = "",
    shot_id: int | None = None, episode_id: int | None = None, job_id: int | None = None,
    ref_asset_ids: list[int] | None = None,
) -> Asset:
    if not result.data:
        raise ValueError(f"Провайдер {result.provider} не повернув файл")
    key = f"{key_prefix}.{EXT.get(result.mime, 'bin')}"
    await storage.aput(key, result.data, result.mime)
    asset = Asset(kind=kind, s3_key=key, mime=result.mime)
    db.add(asset)
    await db.flush()
    db.add(Provenance(
        asset_id=asset.id, provider=result.provider, model=result.model, prompt=prompt,
        negative_prompt=result.params.get("negative_prompt", ""),
        seed=result.seed, params=result.params, ref_asset_ids=ref_asset_ids or [],
        license=result.license, commercial_ok=result.commercial_ok, shot_id=shot_id,
        plan=await plan_of(db, result),
    ))
    db.add(CostEntry(provider=result.provider, amount_usd=result.cost_usd,
                     episode_id=episode_id, job_id=job_id, asset_id=asset.id))
    return asset
