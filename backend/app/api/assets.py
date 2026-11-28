"""Spec 004: REST біблії асетів — референси героїв і локацій."""

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import jobs, storage
from app.api.script import start_job
from app.assets import prompts, service
from app.config import get_settings
from app.db import get_session
from app.models import Asset, Character, Location, Provenance, ReferenceImage, Scene, Shot
from app.providers import registry
from app.providers.fal_image import model_license
from app.schemas import (
    DatasetCheckOut,
    ImageModelsOut,
    JobOut,
    PortraitIn,
    RefOut,
    RefPatch,
    TurnaroundIn,
)

router = APIRouter(prefix="/api/v1", tags=["assets"])
MAX_IMAGE_BYTES = 20 * 1024 * 1024


async def refs_out(db: AsyncSession, refs: list[ReferenceImage]) -> list[RefOut]:
    prov = {p.asset_id: p for p in (await db.scalars(select(Provenance).where(
        Provenance.asset_id.in_([r.asset_id for r in refs])))).all()} if refs else {}
    return [
        RefOut(id=r.id, character_id=r.character_id, location_id=r.location_id, angle=r.angle,
               background=r.background, approved=r.approved, source=r.source,
               provider=prov[r.asset_id].provider if r.asset_id in prov else "",
               model=prov[r.asset_id].model if r.asset_id in prov else "",
               commercial_ok=prov[r.asset_id].commercial_ok if r.asset_id in prov else False)
        for r in refs
    ]


async def _char(db: AsyncSession, cid: int) -> Character:
    c = await db.get(Character, cid)
    if not c:
        raise HTTPException(404, "Персонажа не знайдено")
    return c


async def _loc(db: AsyncSession, lid: int) -> Location:
    loc = await db.get(Location, lid)
    if not loc:
        raise HTTPException(404, "Локацію не знайдено")
    return loc


async def _read_image(file: UploadFile) -> tuple[bytes, str]:
    data = await file.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(413, "Зображення завелике (максимум 20 МБ)")
    mime = service.sniff_image(data)
    if mime is None:
        raise HTTPException(415, "Підтримуються PNG, JPEG і WebP")
    return data, mime


@router.get("/image/models", response_model=ImageModelsOut)
async def image_models():
    """FR-004-04: яка модель працює зараз і чи можна її результат використовувати комерційно."""
    provider = registry.get("image").name
    if provider != "fal":
        return ImageModelsOut(provider=provider, models=[
            {"role": "test", "model": "fake-gradient", "license": "test", "commercial_ok": True}])
    s = get_settings()
    return ImageModelsOut(provider=provider, models=[
        {"role": role, "model": m, "license": model_license(m)[0],
         "commercial_ok": model_license(m)[1]}
        for role, m in (("text-to-image", s.fal_image_model), ("with-refs", s.fal_edit_model))
    ])


# --- Персонажі -----------------------------------------------------------------------

@router.get("/characters/{character_id}/refs", response_model=list[RefOut])
async def character_refs(character_id: int, db: AsyncSession = Depends(get_session)):
    await _char(db, character_id)
    return await refs_out(db, await service.refs_of(db, character_id=character_id))


@router.post("/characters/{character_id}/refs/upload", response_model=RefOut, status_code=201)
async def upload_character_ref(character_id: int, file: UploadFile = File(...),
                               db: AsyncSession = Depends(get_session)):
    """US-004-01: власний ескіз героя."""
    await _char(db, character_id)
    data, mime = await _read_image(file)
    ref = await service.save_upload(db, data, mime, file.filename or "",
                                    character_id=character_id)
    await db.commit()
    return (await refs_out(db, [ref]))[0]


@router.post("/characters/{character_id}/portrait", response_model=JobOut, status_code=202)
async def portrait(character_id: int, data: PortraitIn | None = None,
                   db: AsyncSession = Depends(get_session),
                   runner: jobs.JobRunner = Depends(jobs.get_runner)):
    await _char(db, character_id)
    return await start_job(db, runner, "assets.portrait", None,
                           {"character_id": character_id,
                            "variants": (data or PortraitIn()).variants})


@router.post("/characters/{character_id}/turnaround", response_model=JobOut, status_code=202)
async def turnaround(character_id: int, data: TurnaroundIn,
                     db: AsyncSession = Depends(get_session),
                     runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """US-004-02: розгортка з еталона. Еталон має бути затвердженим."""
    await _char(db, character_id)
    base = await db.get(ReferenceImage, data.base_ref_id)
    if not base or base.character_id != character_id:
        raise HTTPException(404, "Еталонний кадр не знайдено")
    if not base.approved:
        raise HTTPException(409, "Спершу затвердіть еталонний кадр")
    return await start_job(db, runner, "assets.turnaround", None,
                           {"character_id": character_id, "base_ref_id": base.id,
                            "count": data.count})


@router.get("/characters/{character_id}/dataset-check", response_model=DatasetCheckOut)
async def dataset_check(character_id: int, db: AsyncSession = Depends(get_session)):
    """FR-004-03."""
    await _char(db, character_id)
    refs = await service.refs_of(db, character_id=character_id, approved_only=True)
    return DatasetCheckOut(approved=len(refs), warnings=prompts.dataset_warnings(
        [(r.angle, r.background) for r in refs]))


# --- Локації ---------------------------------------------------------------------------

@router.get("/locations/{location_id}/refs", response_model=list[RefOut])
async def location_refs(location_id: int, db: AsyncSession = Depends(get_session)):
    await _loc(db, location_id)
    return await refs_out(db, await service.refs_of(db, location_id=location_id))


@router.post("/locations/{location_id}/refs/upload", response_model=RefOut, status_code=201)
async def upload_location_ref(location_id: int, file: UploadFile = File(...),
                              db: AsyncSession = Depends(get_session)):
    await _loc(db, location_id)
    data, mime = await _read_image(file)
    ref = await service.save_upload(db, data, mime, file.filename or "",
                                    location_id=location_id)
    await db.commit()
    return (await refs_out(db, [ref]))[0]


@router.post("/locations/{location_id}/generate", response_model=JobOut, status_code=202)
async def location_generate(location_id: int, data: PortraitIn | None = None,
                            db: AsyncSession = Depends(get_session),
                            runner: jobs.JobRunner = Depends(jobs.get_runner)):
    await _loc(db, location_id)
    return await start_job(db, runner, "assets.location", None,
                           {"location_id": location_id,
                            "variants": (data or PortraitIn()).variants})


# --- Окремий референс ----------------------------------------------------------------

@router.patch("/refs/{ref_id}", response_model=RefOut)
async def patch_ref(ref_id: int, data: RefPatch, db: AsyncSession = Depends(get_session)):
    """US-004-03: approved=true → кадр потрапляє в APPROVED_REFS."""
    ref = await db.get(ReferenceImage, ref_id)
    if not ref:
        raise HTTPException(404, "Кадр не знайдено")
    for k, v in data.model_dump(exclude_unset=True).items():
        if v is not None:
            setattr(ref, k, v)
    await db.commit()
    return (await refs_out(db, [ref]))[0]


@router.delete("/refs/{ref_id}", status_code=204)
async def delete_ref(ref_id: int, db: AsyncSession = Depends(get_session)):
    """Видаляється кадр біблії; файл і журнал походження лишаються (spec 010)."""
    ref = await db.get(ReferenceImage, ref_id)
    if ref:
        await db.delete(ref)
        await db.commit()


@router.get("/refs/{ref_id}/file")
async def ref_file(ref_id: int, db: AsyncSession = Depends(get_session)):
    ref = await db.get(ReferenceImage, ref_id)
    if not ref:
        raise HTTPException(404, "Кадр не знайдено")
    asset = await db.get(Asset, ref.asset_id)
    return Response(content=await storage.aget(asset.s3_key), media_type=asset.mime,
                    headers={"Cache-Control": "private, max-age=86400"})


@router.get("/shots/{shot_id}/refs", response_model=list[RefOut])
async def shot_refs(shot_id: int, db: AsyncSession = Depends(get_session)):
    """APPROVED_REFS, які піде в промпт кадру цього шоту (spec 005)."""
    shot = await db.get(Shot, shot_id)
    if not shot:
        raise HTTPException(404, "Шот не знайдено")
    from app.script.service import episode_shots

    full = next(s for s in await episode_shots(db, shot.episode_id) if s.id == shot_id)
    scene = await db.get(Scene, shot.scene_id) if shot.scene_id else None
    refs = await service.approved_refs(db, [c.id for c in full.characters],
                                       scene.location_id if scene else None)
    return await refs_out(db, refs)
