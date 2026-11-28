"""Spec 001 (FR-001-01): біблія серіалу — персонажі та локації."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Base, get_session
from app.models import Character, Location, Series
from app.schemas import (
    CharacterIn,
    CharacterOut,
    CharacterPatch,
    LocationIn,
    LocationOut,
    LocationPatch,
)

router = APIRouter(prefix="/api/v1", tags=["bible"])


async def _series_or_404(db: AsyncSession, series_id: int) -> Series:
    series = await db.get(Series, series_id)
    if not series:
        raise HTTPException(404, "Серіал не знайдено")
    return series


async def _get_or_404(db: AsyncSession, model: type[Base], obj_id: int, msg: str):
    obj = await db.get(model, obj_id)
    if not obj:
        raise HTTPException(404, msg)
    return obj


async def _create(db: AsyncSession, model: type[Base], series_id: int, data: BaseModel):
    await _series_or_404(db, series_id)
    obj = model(series_id=series_id, **data.model_dump())
    db.add(obj)
    await db.commit()
    await db.refresh(obj)
    return obj


async def _patch(db: AsyncSession, obj, data: BaseModel):
    for k, v in data.model_dump(exclude_unset=True).items():
        setattr(obj, k, v)
    await db.commit()
    await db.refresh(obj)
    return obj


# --- Персонажі ---------------------------------------------------------------

@router.get("/series/{series_id}/characters", response_model=list[CharacterOut])
async def list_characters(series_id: int, db: AsyncSession = Depends(get_session)):
    await _series_or_404(db, series_id)
    q = select(Character).where(Character.series_id == series_id).order_by(Character.id)
    return (await db.scalars(q)).all()


@router.post("/series/{series_id}/characters", response_model=CharacterOut, status_code=201)
async def create_character(
    series_id: int, data: CharacterIn, db: AsyncSession = Depends(get_session)
):
    return await _create(db, Character, series_id, data)


@router.get("/characters/{character_id}", response_model=CharacterOut)
async def get_character(character_id: int, db: AsyncSession = Depends(get_session)):
    return await _get_or_404(db, Character, character_id, "Персонажа не знайдено")


@router.patch("/characters/{character_id}", response_model=CharacterOut)
async def patch_character(
    character_id: int, data: CharacterPatch, db: AsyncSession = Depends(get_session)
):
    obj = await _get_or_404(db, Character, character_id, "Персонажа не знайдено")
    return await _patch(db, obj, data)


@router.delete("/characters/{character_id}", status_code=204)
async def delete_character(character_id: int, db: AsyncSession = Depends(get_session)):
    obj = await db.get(Character, character_id)
    if obj:
        await db.delete(obj)
        await db.commit()


# --- Локації -----------------------------------------------------------------

@router.get("/series/{series_id}/locations", response_model=list[LocationOut])
async def list_locations(series_id: int, db: AsyncSession = Depends(get_session)):
    await _series_or_404(db, series_id)
    q = select(Location).where(Location.series_id == series_id).order_by(Location.id)
    return (await db.scalars(q)).all()


@router.post("/series/{series_id}/locations", response_model=LocationOut, status_code=201)
async def create_location(
    series_id: int, data: LocationIn, db: AsyncSession = Depends(get_session)
):
    return await _create(db, Location, series_id, data)


@router.get("/locations/{location_id}", response_model=LocationOut)
async def get_location(location_id: int, db: AsyncSession = Depends(get_session)):
    return await _get_or_404(db, Location, location_id, "Локацію не знайдено")


@router.patch("/locations/{location_id}", response_model=LocationOut)
async def patch_location(
    location_id: int, data: LocationPatch, db: AsyncSession = Depends(get_session)
):
    obj = await _get_or_404(db, Location, location_id, "Локацію не знайдено")
    return await _patch(db, obj, data)


@router.delete("/locations/{location_id}", status_code=204)
async def delete_location(location_id: int, db: AsyncSession = Depends(get_session)):
    obj = await db.get(Location, location_id)
    if obj:
        await db.delete(obj)
        await db.commit()
