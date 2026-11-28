"""Spec 004: генерація й затвердження референсів героїв і локацій, APPROVED_REFS."""

import random
from itertools import zip_longest

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import storage
from app.assets import prompts
from app.jobs import handler
from app.ledger import store_result
from app.models import Asset, Character, Job, Location, ReferenceImage, Series
from app.providers import registry
from app.providers.base import ProviderResult

MAX_REFS = 14
IMAGE_MAGIC = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg"}


def sniff_image(data: bytes) -> str | None:
    for magic, mime in IMAGE_MAGIC.items():
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def spec_of(c: Character) -> prompts.CharacterSpec:
    return prompts.CharacterSpec(c.name, c.look_md, c.personality_md, tuple(c.palette or ()))


async def refs_of(db: AsyncSession, *, character_id: int | None = None,
                  location_id: int | None = None, approved_only: bool = False
                  ) -> list[ReferenceImage]:
    q = select(ReferenceImage)
    if character_id is not None:
        q = q.where(ReferenceImage.character_id == character_id)
    if location_id is not None:
        q = q.where(ReferenceImage.location_id == location_id)
    if approved_only:
        q = q.where(ReferenceImage.approved.is_(True))
    return list((await db.scalars(q.order_by(ReferenceImage.id))).all())


async def approved_refs(db: AsyncSession, character_ids: list[int],
                        location_id: int | None = None, limit: int = MAX_REFS
                        ) -> list[ReferenceImage]:
    """US-004-03: APPROVED_REFS для промпту — герої по черзі, потім локація, не більше limit."""
    per_char = [await refs_of(db, character_id=cid, approved_only=True) for cid in character_ids]
    out = [r for group in zip_longest(*per_char) for r in group if r is not None]
    if location_id is not None:
        out += await refs_of(db, location_id=location_id, approved_only=True)
    return out[:limit]


async def ref_bytes(db: AsyncSession, refs: list[ReferenceImage]) -> list[bytes]:
    out = []
    for r in refs:
        asset = await db.get(Asset, r.asset_id)
        out.append(await storage.aget(asset.s3_key))
    return out


async def _save(db: AsyncSession, job: Job | None, result: ProviderResult, prompt: str, *,
                character_id: int | None = None, location_id: int | None = None,
                angle: str = "", background: str = "", source: str = "generated",
                ref_ids: list[int] | None = None) -> ReferenceImage:
    owner = f"characters/{character_id}" if character_id else f"locations/{location_id}"
    asset = await store_result(
        db, key_prefix=f"bible/{owner}/{random.getrandbits(48):012x}", kind="image",
        result=result, prompt=prompt, job_id=job.id if job else None,
        ref_asset_ids=ref_ids or [],
    )
    ref = ReferenceImage(character_id=character_id, location_id=location_id,
                         asset_id=asset.id, angle=angle, background=background, source=source)
    db.add(ref)
    await db.flush()
    return ref


async def _character(db: AsyncSession, cid: int) -> tuple[Character, Series]:
    c = await db.get(Character, cid)
    if c is None:
        raise LookupError("Персонажа не знайдено")
    return c, await db.get(Series, c.series_id)


async def _progress(db: AsyncSession, job: Job, done: int, total: int) -> None:
    job.progress = round(0.1 + 0.9 * done / total, 2)
    await db.commit()


@handler("assets.portrait")
async def generate_portrait(db: AsyncSession, job: Job) -> dict:
    """US-004-01: варіанти портрета з опису (+ затверджені ескізи як референси)."""
    c, series = await _character(db, job.payload["character_id"])
    n = max(1, min(int(job.payload.get("variants", 4)), 8))
    refs = await refs_of(db, character_id=c.id, approved_only=True)
    refs = refs[:MAX_REFS]
    data = await ref_bytes(db, refs)
    prompt = prompts.portrait_prompt(series.style_preset, spec_of(c))
    image = registry.get("image")
    created = []
    for i in range(n):
        res = await image.generate(prompt, refs=data, aspect="3:4",
                                   negative_prompt=prompts.NEGATIVE,
                                   seed=random.randint(0, 2**31 - 1))
        ref = await _save(db, job, res, prompt, character_id=c.id, angle=f"портрет {i + 1}",
                          background="plain light", ref_ids=[r.asset_id for r in refs])
        created.append(ref.id)
        await _progress(db, job, i + 1, n)
    return {"created": created, "provider": image.name}


@handler("assets.turnaround")
async def generate_turnaround(db: AsyncSession, job: Job) -> dict:
    """US-004-02: розгортка ракурсів з одного еталона."""
    c, series = await _character(db, job.payload["character_id"])
    base = await db.get(ReferenceImage, job.payload["base_ref_id"])
    if base is None or base.character_id != c.id:
        raise ValueError("Еталонний кадр не належить цьому персонажу")
    count = max(1, min(int(job.payload.get("count", prompts.TURNAROUND_DEFAULT)),
                       prompts.TURNAROUND_MAX))
    [base_bytes] = await ref_bytes(db, [base])
    image = registry.get("image")
    seed = random.randint(0, 2**31 - 1)  # один seed — стабільніше світло й стиль
    created = []
    for i, angle in enumerate(prompts.ANGLES[:count]):
        prompt = prompts.angle_prompt(series.style_preset, spec_of(c), angle)
        res = await image.generate(prompt, refs=[base_bytes], aspect="3:4",
                                   negative_prompt=prompts.NEGATIVE, seed=seed)
        ref = await _save(db, job, res, prompt, character_id=c.id, angle=angle,
                          background="plain light", ref_ids=[base.asset_id])
        created.append(ref.id)
        await _progress(db, job, i + 1, count)
    return {"created": created, "provider": image.name}


@handler("assets.location")
async def generate_location(db: AsyncSession, job: Job) -> dict:
    loc = await db.get(Location, job.payload["location_id"])
    if loc is None:
        raise LookupError("Локацію не знайдено")
    series = await db.get(Series, loc.series_id)
    n = max(1, min(int(job.payload.get("variants", 4)), 8))
    refs = (await refs_of(db, location_id=loc.id, approved_only=True))[:MAX_REFS]
    data = await ref_bytes(db, refs)
    image = registry.get("image")
    created = []
    for i in range(n):
        prompt = prompts.location_prompt(series.style_preset, loc.name, loc.description_md, i)
        res = await image.generate(prompt, refs=data, aspect=series.default_aspect,
                                   negative_prompt=prompts.NEGATIVE,
                                   seed=random.randint(0, 2**31 - 1))
        ref = await _save(db, job, res, prompt, location_id=loc.id, angle=f"варіант {i + 1}",
                          ref_ids=[r.asset_id for r in refs])
        created.append(ref.id)
        await _progress(db, job, i + 1, n)
    return {"created": created, "provider": image.name}


async def save_upload(db: AsyncSession, data: bytes, mime: str, filename: str, *,
                      character_id: int | None = None,
                      location_id: int | None = None) -> ReferenceImage:
    """US-004-01: власний ескіз — авторський твір, комерційно чистий."""
    result = ProviderResult(data=data, mime=mime, provider="upload", model="own-artwork",
                            license="own-artwork", commercial_ok=True,
                            params={"filename": filename})
    return await _save(db, None, result, "", character_id=character_id,
                       location_id=location_id, angle="ескіз", source="upload")


async def noncommercial_refs(db: AsyncSession, refs: list[ReferenceImage]) -> set[int]:
    """FR-004-04: id референсів, створених некомерційними моделями."""
    from app.models import Provenance

    if not refs:
        return set()
    by_asset = {r.asset_id: r.id for r in refs}
    rows = (await db.scalars(select(Provenance).where(
        Provenance.asset_id.in_(by_asset), Provenance.commercial_ok.is_(False)))).all()
    return {by_asset[p.asset_id] for p in rows}
