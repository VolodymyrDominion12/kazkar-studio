"""Spec 009: REST публікації на YouTube — канал, чернетки, метадані, обкладинка, завантаження."""

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import jobs, storage
from app.api.script import start_job
from app.api.series import touch_stage
from app.db import get_session
from app.models import Asset, Episode, Publication, Series, Short
from app.pipeline import stages as pl
from app.providers.base import PublishError
from app.publishing import meta as m
from app.publishing import service
from app.schemas import (
    JobOut,
    PublicationIn,
    PublicationOut,
    PublicationPatch,
    PublishAccountOut,
    QuotaOut,
    ThumbFrameIn,
    ThumbGenerateIn,
)

router = APIRouter(prefix="/api/v1", tags=["publish"])
oauth = APIRouter(include_in_schema=False)


async def _episode(db: AsyncSession, episode_id: int) -> Episode:
    ep = await db.get(Episode, episode_id)
    if not ep:
        raise HTTPException(404, "Серію не знайдено")
    return ep


async def _pub(db: AsyncSession, publication_id: int) -> Publication:
    pub = await db.get(Publication, publication_id)
    if not pub:
        raise HTTPException(404, "Публікацію не знайдено")
    return pub


def _editable(pub: Publication) -> None:
    if pub.status not in ("draft", "failed"):
        raise HTTPException(409, "Відео вже завантажено — змінюйте його в YouTube Studio")


async def pub_out(db: AsyncSession, pub: Publication) -> PublicationOut:
    ep = await db.get(Episode, pub.episode_id)
    series = await db.get(Series, ep.series_id)
    suggested, hint = m.synthetic_hint(series.style_preset)
    return PublicationOut(
        id=pub.id, episode_id=pub.episode_id, short_id=pub.short_id, provider=pub.provider,
        title=pub.title, description=pub.description, tags=pub.tags or [],
        language=pub.language, category_id=pub.category_id, made_for_kids=pub.made_for_kids,
        synthetic=pub.synthetic, synthetic_hint=hint, synthetic_suggested=suggested,
        privacy=pub.privacy, publish_at=pub.publish_at,
        publish_at_local=service.to_local(pub.publish_at), playlist_id=pub.playlist_id,
        thumbnail_asset_id=pub.thumbnail_asset_id, thumbnail_source=pub.thumbnail_source,
        status=pub.status, progress=pub.progress, video_id=pub.video_id,
        url=m.youtube_url(pub.video_id, bool(pub.short_id)) if pub.video_id else "",
        remote=pub.remote or {}, error=pub.error,
        problems=await service.problems(db, pub) if pub.status in ("draft", "failed") else [])


# --- Канал (US-009-01) --------------------------------------------------------------------

async def account_out(db: AsyncSession) -> PublishAccountOut:
    acc = await service.account(db)
    await db.commit()
    return PublishAccountOut(provider=acc.provider, connected=acc.connected_at is not None,
                             channel_id=acc.channel_id, channel_title=acc.channel_title,
                             connected_at=acc.connected_at, real=acc.provider != "fake")


@router.get("/publish/account", response_model=PublishAccountOut)
async def get_account(db: AsyncSession = Depends(get_session)):
    return await account_out(db)


@router.post("/publish/account/disconnect", response_model=PublishAccountOut)
async def disconnect(db: AsyncSession = Depends(get_session)):
    acc = await service.account(db)
    service.forget_creds(acc)
    acc.connected_at, acc.channel_id, acc.channel_title = None, "", ""
    await db.commit()
    return await account_out(db)


@oauth.get("/publish/youtube/connect")
async def connect(db: AsyncSession = Depends(get_session)):
    """US-009-01: перенаправлення на сторінку згоди Google (для Fake — одразу назад)."""
    return RedirectResponse(await service.start_connect(db), status_code=303)


@oauth.get("/publish/youtube/callback")
async def callback(code: str = "", state: str = "", error: str = "",
                   db: AsyncSession = Depends(get_session)):
    if error:
        return RedirectResponse(f"/settings?publish_error={error}#publish", status_code=303)
    try:
        await service.finish_connect(db, code, state)
    except PublishError as e:
        raise HTTPException(400, str(e)) from e
    return RedirectResponse("/settings#publish", status_code=303)


@router.get("/publish/playlists")
async def playlists(db: AsyncSession = Depends(get_session)):
    try:
        acc, prov, creds = await service.connected(db)
        items = await prov.playlists(creds)
        await service.record_quota(db, prov.name, "playlists.list")
        service.save_creds(acc, creds)
    except PublishError as e:
        raise HTTPException(409, str(e)) from e
    await db.commit()
    return items


@router.get("/publish/quota", response_model=QuotaOut)
async def quota(db: AsyncSession = Depends(get_session)):
    """FR-009-06: витрата квоти YouTube API за сьогодні (день — за тихоокеанським часом)."""
    return await service.quota_today(db)


# --- Чернетки й метадані (US-009-02, US-009-03) -------------------------------------------

@router.get("/episodes/{episode_id}/publications", response_model=list[PublicationOut])
async def list_publications(episode_id: int, db: AsyncSession = Depends(get_session)):
    await _episode(db, episode_id)
    rows = (await db.scalars(select(Publication).where(Publication.episode_id == episode_id)
                             .order_by(Publication.short_id.is_not(None), Publication.id))).all()
    out = [await pub_out(db, p) for p in rows]
    await db.commit()
    return out


@router.post("/episodes/{episode_id}/publications", response_model=PublicationOut,
             status_code=201)
async def create_publication(episode_id: int, data: PublicationIn | None = None,
                             db: AsyncSession = Depends(get_session)):
    ep = await _episode(db, episode_id)
    short = None
    if data and data.short_id:
        short = await db.get(Short, data.short_id)
        if not short or short.episode_id != ep.id:
            raise HTTPException(404, "Short не знайдено")
    pub = await service.create_draft(db, ep, short)
    await db.commit()
    return await pub_out(db, pub)


@router.get("/publications/{publication_id}", response_model=PublicationOut)
async def get_publication(publication_id: int, db: AsyncSession = Depends(get_session)):
    return await pub_out(db, await _pub(db, publication_id))


@router.patch("/publications/{publication_id}", response_model=PublicationOut)
async def patch_publication(publication_id: int, data: PublicationPatch,
                            db: AsyncSession = Depends(get_session)):
    pub = await _pub(db, publication_id)
    _editable(pub)
    upd = data.model_dump(exclude_unset=True)
    if upd.pop("clear_publish_at", False):
        pub.publish_at = None
    if "publish_at" in upd and upd["publish_at"] is not None:
        upd["publish_at"] = service.parse_local(upd["publish_at"].isoformat())
    if "title" in upd:
        upd["title"] = m.fit_title(upd["title"])
    if "description" in upd:
        upd["description"] = m.fit_description(upd["description"])
    if "tags" in upd:
        upd["tags"] = m.fit_tags(upd["tags"])
    for k, v in upd.items():
        setattr(pub, k, v)
    await touch_stage(db, pub.episode_id, pl.Stage.PUBLISH)
    await db.commit()
    return await pub_out(db, pub)


@router.delete("/publications/{publication_id}", status_code=204)
async def delete_publication(publication_id: int, db: AsyncSession = Depends(get_session)):
    pub = await _pub(db, publication_id)
    _editable(pub)
    await db.delete(pub)
    await db.commit()


@router.post("/publications/{publication_id}/suggest", response_model=JobOut, status_code=202)
async def suggest(publication_id: int, db: AsyncSession = Depends(get_session),
                  runner: jobs.JobRunner = Depends(jobs.get_runner)):
    """US-009-02: LLM пропонує назву, опис і теги; таймкоди — зі сцен таймлайна."""
    pub = await _pub(db, publication_id)
    _editable(pub)
    return await start_job(db, runner, "publish.suggest", pub.episode_id,
                           {"publication_id": pub.id})


@router.post("/publications/{publication_id}/thumbnail/frame", response_model=PublicationOut)
async def thumbnail_frame(publication_id: int, data: ThumbFrameIn,
                          db: AsyncSession = Depends(get_session)):
    pub = await _pub(db, publication_id)
    _editable(pub)
    try:
        await service.thumbnail_from_frame(db, pub, data.at_s)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    await db.commit()
    return await pub_out(db, pub)


@router.post("/publications/{publication_id}/thumbnail/upload", response_model=PublicationOut)
async def thumbnail_upload(publication_id: int, file: UploadFile = File(...),
                           db: AsyncSession = Depends(get_session)):
    pub = await _pub(db, publication_id)
    _editable(pub)
    data = await file.read(service.THUMB_MAX_BYTES + 1)
    try:
        await service.thumbnail_upload(db, pub, data, file.content_type or "",
                                       file.filename or "")
    except ValueError as e:
        raise HTTPException(422, str(e)) from e
    await db.commit()
    return await pub_out(db, pub)


@router.post("/publications/{publication_id}/thumbnail/generate", response_model=JobOut,
             status_code=202)
async def thumbnail_generate(publication_id: int, data: ThumbGenerateIn | None = None,
                             db: AsyncSession = Depends(get_session),
                             runner: jobs.JobRunner = Depends(jobs.get_runner)):
    pub = await _pub(db, publication_id)
    _editable(pub)
    return await start_job(db, runner, "publish.thumbnail", pub.episode_id,
                           {"publication_id": pub.id, "prompt": (data.prompt if data else "")})


@router.get("/publications/{publication_id}/thumbnail")
async def thumbnail_file(publication_id: int, db: AsyncSession = Depends(get_session)):
    pub = await _pub(db, publication_id)
    if not pub.thumbnail_asset_id:
        raise HTTPException(404, "Обкладинки немає")
    a = await db.get(Asset, pub.thumbnail_asset_id)
    return Response(await storage.aget(a.s3_key), media_type=a.mime,
                    headers={"Cache-Control": "no-store"})


# --- Завантаження і статус (FR-009-01, FR-009-04..06, US-009-04) ----------------------------

@router.post("/publications/{publication_id}/publish", response_model=JobOut, status_code=202)
async def publish(publication_id: int, db: AsyncSession = Depends(get_session),
                  runner: jobs.JobRunner = Depends(jobs.get_runner)):
    pub = await _pub(db, publication_id)
    _editable(pub)
    found = await service.problems(db, pub)
    if found:  # FR-009-04: блокування з переліком причин
        raise HTTPException(409, {"message": "Публікацію заблоковано", "problems": found})
    return await start_job(db, runner, "publish.upload", pub.episode_id,
                           {"publication_id": pub.id})


@router.post("/publications/{publication_id}/refresh", response_model=PublicationOut)
async def refresh(publication_id: int, db: AsyncSession = Depends(get_session)):
    """US-009-04: оновити статус з YouTube (1 одиниця квоти)."""
    pub = await _pub(db, publication_id)
    if not pub.video_id:
        raise HTTPException(409, "Відео ще не завантажено")
    try:
        await service.refresh(db, pub)
    except PublishError as e:
        raise HTTPException(409, str(e)) from e
    await db.commit()
    return await pub_out(db, pub)
