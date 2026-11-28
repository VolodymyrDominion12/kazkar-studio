"""Spec 009: підключення каналу, квота, перевірки, задачі публікації."""

import asyncio
import json
import logging
import os
import random
import secrets
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import jobs, storage
from app.api.series import load_statuses, touch_stage
from app.config import get_settings
from app.jobs import handler
from app.ledger import store_result
from app.models import (
    ApiQuota,
    Asset,
    Character,
    Episode,
    Job,
    Publication,
    PublishAccount,
    ScriptVersion,
    Series,
    Short,
)
from app.pipeline import stages as pl
from app.providers import registry
from app.providers.base import ProviderResult, PublishError, RemoteStatus, UploadMeta
from app.providers.youtube import QUOTA_COST
from app.publishing import meta as m
from app.storyboard.service import latest_render

log = logging.getLogger(__name__)

PACIFIC = ZoneInfo("America/Los_Angeles")  # Google скидає квоту опівночі за цим часом
MIN_LEAD = timedelta(minutes=15)  # publishAt — щонайменше за 15 хв від зараз
POLL_S, POLL_TRIES = 15.0, 60  # опитування обробки: до 15 хв
THUMB_MAX_BYTES = 2 * 1024 * 1024  # ⚠️ ліміт обкладинки YouTube для каналу — 2 МБ
UPLOAD_EXTRA_UNITS = QUOTA_COST["thumbnails.set"] + QUOTA_COST["playlistItems.insert"] + 10
DONE = {"scheduled", "published"}


class PublishMetaDraft(BaseModel):
    """US-009-02: що пропонує LLM (таймкоди рахуються з таймлайна, не LLM)."""

    title: str = Field(max_length=150)
    description: str = Field(max_length=4000)
    tags: list[str] = Field(default_factory=list, max_length=30)


# --- Провайдер і токени (US-009-01, ст. 8) -------------------------------------------------

def provider_name() -> str:
    return registry.get("publish").name


def provider(name: str | None = None):
    return registry.get_strict("publish", name or provider_name())


def _token_path() -> Path:
    return Path(get_settings().youtube_token_file)


def save_creds(acc: PublishAccount, creds: dict) -> None:
    """Ст. 8: токени — у файлі з правами 600; у БД лише шлях."""
    path = Path(acc.token_ref) if acc.token_ref else _token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if path.is_file():
        data = json.loads(path.read_text() or "{}")
    data[acc.provider] = creds
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    acc.token_ref = str(path)


def load_creds(acc: PublishAccount) -> dict:
    path = Path(acc.token_ref)
    if not acc.token_ref or not path.is_file():
        raise PublishError("Файл токенів не знайдено — підключіть канал знову")
    creds = json.loads(path.read_text() or "{}").get(acc.provider)
    if not creds:
        raise PublishError("Токени каналу відсутні — підключіть канал знову")
    return creds


def forget_creds(acc: PublishAccount) -> None:
    path = Path(acc.token_ref)
    if acc.token_ref and path.is_file():
        data = json.loads(path.read_text() or "{}")
        data.pop(acc.provider, None)
        path.write_text(json.dumps(data))


async def account(db: AsyncSession, name: str | None = None) -> PublishAccount:
    name = name or provider_name()
    acc = await db.scalar(select(PublishAccount).where(PublishAccount.provider == name))
    if acc is None:
        acc = PublishAccount(provider=name)
        db.add(acc)
        await db.flush()
    return acc


def redirect_uri() -> str:
    return get_settings().public_base_url.rstrip("/") + "/publish/youtube/callback"


async def start_connect(db: AsyncSession) -> str:
    acc = await account(db)
    acc.oauth_state = secrets.token_urlsafe(24)
    await db.commit()
    return provider(acc.provider).auth_url(acc.oauth_state, redirect_uri())


async def finish_connect(db: AsyncSession, code: str, state: str) -> PublishAccount:
    acc = await account(db)
    if not state or not secrets.compare_digest(state, acc.oauth_state or ""):
        raise PublishError("Невірний state — почніть підключення знову")
    prov = provider(acc.provider)
    creds = await prov.exchange_code(code, redirect_uri())
    ch = await prov.channel(creds)
    await record_quota(db, acc.provider, "channels.list")
    save_creds(acc, creds)
    acc.channel_id, acc.channel_title = ch["id"], ch["title"]
    acc.oauth_state, acc.connected_at = "", datetime.now(UTC)
    await db.commit()
    return acc


async def connected(db: AsyncSession) -> tuple[PublishAccount, object, dict]:
    acc = await account(db)
    if acc.connected_at is None:
        raise PublishError("Спершу підключіть YouTube-канал (Налаштування → Публікація)")
    return acc, provider(acc.provider), load_creds(acc)


# --- Квота (FR-009-06) ---------------------------------------------------------------------

def quota_day(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).astimezone(PACIFIC).date().isoformat()


async def record_quota(db: AsyncSession, prov: str, method: str,
                       publication_id: int | None = None) -> None:
    db.add(ApiQuota(provider=prov, day=quota_day(), method=method,
                    units=QUOTA_COST.get(method, 1), publication_id=publication_id))
    await db.flush()


async def quota_today(db: AsyncSession, prov: str | None = None) -> dict:
    prov = prov or provider_name()
    day = quota_day()
    rows = (await db.execute(select(ApiQuota.method, func.sum(ApiQuota.units), func.count())
                             .where(ApiQuota.provider == prov, ApiQuota.day == day)
                             .group_by(ApiQuota.method))).all()
    uploads = sum(n for method, _, n in rows if method == "videos.insert")
    units = sum(u for method, u, _ in rows if method != "videos.insert")
    s = get_settings()
    return {"day": day, "provider": prov, "units": int(units or 0),
            "units_limit": s.youtube_quota_per_day, "uploads": uploads,
            "uploads_limit": s.youtube_uploads_per_day,
            "by_method": {method: int(u or 0) for method, u, _ in rows}}


async def quota_problem(db: AsyncSession, prov: str) -> str | None:
    q = await quota_today(db, prov)
    if q["uploads"] >= q["uploads_limit"]:
        return (f"Ліміт завантажень на сьогодні вичерпано ({q['uploads']}/{q['uploads_limit']}) — "
                "скидання опівночі за тихоокеанським часом")
    if q["units"] + UPLOAD_EXTRA_UNITS > q["units_limit"]:
        return (f"Квоти API на сьогодні замало ({q['units']}/{q['units_limit']} одиниць; "
                f"потрібно ще ≈ {UPLOAD_EXTRA_UNITS} на обкладинку й плейлист)")
    return None


# --- Перевірки перед публікацією (FR-009-02, FR-009-04, FR-009-05) ------------------------

async def video_source(db: AsyncSession, pub: Publication) -> tuple[int | None, str | None]:
    """(asset_id відео, проблема)."""
    if pub.short_id:
        from app.shorts.service import short_status

        short = await db.get(Short, pub.short_id)
        if short is None or short.asset_id is None:
            return None, "Short ще не відрендерено"
        if await short_status(db, short) != "fresh":
            return None, "Short застарів — відрендеріть його знову"
        return short.asset_id, None
    from app.assembly.service import final_problem

    ep = await db.get(Episode, pub.episode_id)
    problem = await final_problem(db, ep)
    if problem:
        return None, problem
    final = await latest_render(db, ep.id, "final")
    return final.asset_id, None


async def problems(db: AsyncSession, pub: Publication, *, quota: bool = True) -> list[str]:
    """Усі причини, з яких цю публікацію зараз не можна завантажити (порожньо — можна)."""
    from app.licensing import blocking, license_check

    out: list[str] = []
    statuses = await load_statuses(db, pub.episode_id)
    if not pl.can_start(pl.Stage.PUBLISH, statuses):
        missing = [pl.STAGE_TITLES_UA[s] for s in pl.required_before(pl.Stage.PUBLISH)
                   if statuses.get(s) != pl.Status.APPROVED]
        out.append("Спершу затвердіть: " + ", ".join(missing))
    _, problem = await video_source(db, pub)
    if problem:
        out.append(problem)
    if not pub.title.strip():
        out.append("Порожня назва")
    if pub.made_for_kids is None:
        out.append("Оберіть «Створено для дітей»: так чи ні (обов'язково, FR-009-02)")
    if pub.synthetic is None:
        out.append("Оберіть, чи позначати синтетичний вміст (FR-009-03)")
    if pub.publish_at is not None and as_utc(pub.publish_at) < datetime.now(UTC) + MIN_LEAD:
        out.append("Час публікації має бути щонайменше за 15 хв від зараз")
    for i in blocking(await license_check(db, pub.episode_id))[:10]:  # FR-009-04
        out.append(f"Ліцензія: асет #{i.asset_id} ({i.provider} · {i.model}"
                   f"{' · ' + i.shot_code if i.shot_code else ''}) — {i.reason}")
    acc = await account(db)
    if acc.connected_at is None:
        out.append("YouTube-канал не підключено (Налаштування → Публікація)")
    if quota:
        q = await quota_problem(db, acc.provider)
        if q:
            out.append(q)
    return out


def as_utc(dt: datetime) -> datetime:
    """SQLite повертає час без поясу — у БД він завжди UTC."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def parse_local(value: str) -> datetime | None:
    """Дата/час із форми (часовий пояс PUBLISH_TIMEZONE) → UTC."""
    if not value.strip():
        return None
    dt = datetime.fromisoformat(value.strip())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(get_settings().publish_timezone))
    return dt.astimezone(UTC)


def to_local(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return as_utc(dt).astimezone(ZoneInfo(get_settings().publish_timezone)).strftime(
        "%Y-%m-%dT%H:%M")


# --- Створення чернетки --------------------------------------------------------------------

async def episode_publication(db: AsyncSession, episode_id: int) -> Publication | None:
    return await db.scalar(select(Publication).where(
        Publication.episode_id == episode_id, Publication.short_id.is_(None))
        .order_by(Publication.id.desc()).limit(1))


async def create_draft(db: AsyncSession, ep: Episode, short: Short | None = None) -> Publication:
    pub = Publication(episode_id=ep.id, short_id=short.id if short else None,
                      provider=provider_name(), title=m.fit_title(short.title if short else
                                                                  ep.title),
                      description="", tags=[], language="uk", category_id="1",
                      made_for_kids=None, synthetic=None, privacy="private", publish_at=None,
                      playlist_id="", thumbnail_source="", status="draft", progress=0.0,
                      video_id="", upload_session="", remote={}, error="")
    db.add(pub)
    await db.flush()
    await touch_stage(db, ep.id, pl.Stage.PUBLISH)
    return pub


# --- Метадані від LLM (US-009-02) ---------------------------------------------------------

async def scene_chapters(db: AsyncSession, ep: Episode) -> list[m.Chapter]:
    from app.assembly.service import current
    from app.models import Location, Scene, Shot

    _, _, r = await current(db, ep)
    shots = {s.id: s for s in (await db.scalars(select(Shot).where(
        Shot.episode_id == ep.id))).all()}
    scenes = {s.id: s for s in (await db.scalars(select(Scene).where(
        Scene.episode_id == ep.id))).all()}
    locs = dict((await db.execute(select(Location.id, Location.name))).all())
    out, seen = [], set()
    for v in r.video:
        shot = shots.get(v.shot_id) if v.shot_id else None
        if shot is None or shot.scene_id in seen:
            continue
        seen.add(shot.scene_id)
        sc = scenes.get(shot.scene_id)
        title = (locs.get(sc.location_id) if sc else "") or (sc.summary[:60] if sc else "") \
            or f"Сцена {sc.number if sc else len(out) + 1}"
        out.append(m.Chapter(round(v.start, 2), title))
    return m.chapters(out, r.duration)


async def short_related_url(db: AsyncSession, short: Short) -> str:
    if short.related_video:
        return short.related_video
    pub = await episode_publication(db, short.related_episode_id or short.episode_id)
    return m.youtube_url(pub.video_id) if pub and pub.video_id else ""


@handler("publish.suggest")
async def suggest_meta(db: AsyncSession, job: Job) -> dict:
    pub = await db.get(Publication, job.payload["publication_id"])
    ep = await db.get(Episode, pub.episode_id)
    series = await db.get(Series, ep.series_id)
    script = await db.scalar(select(ScriptVersion).where(ScriptVersion.episode_id == ep.id)
                             .order_by(ScriptVersion.id.desc()).limit(1))
    names = (await db.scalars(select(Character.name).where(
        Character.series_id == series.id))).all()
    short = await db.get(Short, pub.short_id) if pub.short_id else None
    kind = "YouTube Shorts (вертикальний фрагмент до 60 с)" if short else "повна серія"
    prompt = (f"Серіал: {series.title} (вік {series.audience_age})\n"
              f"Назва серії: {ep.title}\nФормат: {kind}\n"
              f"Герої: {', '.join(names) or '—'}\nСвіт: {series.world_bible_md[:1500]}\n"
              + (f"Фрагмент: {short.title}\n" if short else "")
              + f"\nСценарій:\n{(script.text_md if script else '')[:6000]}")
    system = ("Ти — редактор дитячого YouTube-каналу українською. Запропонуй назву (до 90 "
              "символів, без клікбейту й великих літер), короткий теплий опис для батьків "
              "(2–4 речення, без посилань і таймкодів) і 8–15 тегів. Без лякливих слів.")
    res = await registry.get("llm").structured(system, prompt, PublishMetaDraft)
    jobs.record_cost(db, job, res)
    draft = res.value
    chs = [] if short else await scene_chapters(db, ep)
    related = await short_related_url(db, short) if short else ""
    pub.title = m.fit_title(draft.title)
    pub.description = m.compose_description(draft.description, chs, related)
    pub.tags = m.fit_tags(draft.tags + (["Shorts"] if short else []))
    await db.commit()
    return {"title": pub.title, "chapters": len(chs), "tags": len(pub.tags),
            "cost_usd": res.cost_usd}


# --- Обкладинка (US-009-03) ---------------------------------------------------------------

def extract_frame(video: bytes, at_s: float) -> bytes:
    with tempfile.TemporaryDirectory() as d:
        src, out = Path(d) / "v.mp4", Path(d) / "thumb.jpg"
        src.write_bytes(video)
        cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-ss", f"{max(at_s, 0):.3f}",
               "-i", str(src), "-frames:v", "1", "-vf",
               "scale='if(gt(iw,ih),1280,-2)':'if(gt(iw,ih),-2,1280)'", "-q:v", "2", str(out)]
        try:
            subprocess.run(cmd, capture_output=True, check=True, timeout=120)
        except subprocess.CalledProcessError as e:
            raise ValueError(f"ffmpeg: {e.stderr.decode(errors='replace')[-300:]}") from e
        if not out.exists() or out.stat().st_size == 0:
            raise ValueError("Кадр за межами відео")
        return out.read_bytes()


async def thumbnail_from_frame(db: AsyncSession, pub: Publication, at_s: float) -> Asset:
    asset_id, problem = await video_source(db, pub)
    if problem:
        raise ValueError(problem)
    video = await storage.aget((await db.get(Asset, asset_id)).s3_key)
    jpg = await asyncio.to_thread(extract_frame, video, at_s)
    res = ProviderResult(data=jpg, mime="image/jpeg", provider="ffmpeg", model="thumbnail-frame",
                         license="derived", commercial_ok=True, params={"at_s": at_s})
    asset = await store_result(db, key_prefix=f"episodes/{pub.episode_id}/publish/thumb_frame_"
                               f"{random.getrandbits(40):010x}", kind="image", result=res,
                               episode_id=pub.episode_id, ref_asset_ids=[asset_id])
    pub.thumbnail_asset_id, pub.thumbnail_source = asset.id, "frame"
    return asset


async def thumbnail_upload(db: AsyncSession, pub: Publication, data: bytes, mime: str,
                           filename: str) -> Asset:
    if mime not in ("image/jpeg", "image/png"):
        raise ValueError("Обкладинка — JPEG або PNG")
    if len(data) > THUMB_MAX_BYTES:
        raise ValueError("Обкладинка більша за 2 МБ")
    res = ProviderResult(data=data, mime=mime, provider="upload", model="thumbnail-file",
                         license="own-or-licensed", commercial_ok=True,
                         params={"filename": filename})
    asset = await store_result(db, key_prefix=f"episodes/{pub.episode_id}/publish/thumb_upload_"
                               f"{random.getrandbits(40):010x}", kind="image", result=res,
                               episode_id=pub.episode_id)
    pub.thumbnail_asset_id, pub.thumbnail_source = asset.id, "upload"
    return asset


@handler("publish.thumbnail")
async def thumbnail_generate(db: AsyncSession, job: Job) -> dict:
    """US-009-03: обкладинка від ImageProvider з референсами героїв серіалу."""
    from app.assets.service import approved_refs, ref_bytes

    pub = await db.get(Publication, job.payload["publication_id"])
    ep = await db.get(Episode, pub.episode_id)
    series = await db.get(Series, ep.series_id)
    char_ids = (await db.scalars(select(Character.id).where(
        Character.series_id == series.id))).all()
    refs = await approved_refs(db, list(char_ids))
    data = await ref_bytes(db, refs)
    prompt = (job.payload.get("prompt") or f"Обкладинка дитячого мультфільму «{ep.title}»") + \
        ". Яскрава обкладинка YouTube, великі виразні герої, чистий фон, без тексту."
    aspect = "9:16" if pub.short_id or ep.aspect == "9:16" else "16:9"
    res = await registry.get("image").generate(prompt, refs=data, aspect=aspect)
    asset = await store_result(db, key_prefix=f"episodes/{ep.id}/publish/thumb_gen_{job.id}",
                               kind="image", result=res, prompt=prompt, episode_id=ep.id,
                               job_id=job.id, ref_asset_ids=[r.asset_id for r in refs])
    pub.thumbnail_asset_id, pub.thumbnail_source = asset.id, "generated"
    await db.commit()
    return {"asset_id": asset.id, "cost_usd": res.cost_usd, "commercial_ok": res.commercial_ok}


# --- Завантаження й статус (FR-009-01, FR-009-05, US-009-04) -------------------------------

def apply_remote(pub: Publication, st: RemoteStatus) -> None:
    pub.remote = {**(pub.remote or {}), "upload_status": st.upload_status,
                  "processing_status": st.processing_status, "privacy": st.privacy,
                  "publish_at": st.publish_at, "checked_at": datetime.now(UTC).isoformat()}
    if st.upload_status in ("failed", "rejected", "deleted"):
        pub.status, pub.error = "failed", f"YouTube: {st.upload_status}"
    elif st.processing_status in ("failed", "terminated"):
        pub.status, pub.error = "failed", f"YouTube: обробка {st.processing_status}"
    elif st.upload_status != "processed" and st.processing_status != "succeeded":
        pub.status = "processing"
    elif st.privacy in ("public", "unlisted"):
        pub.status = "published"
    elif st.privacy == "private" and st.publish_at:
        pub.status = "scheduled"
    else:
        pub.status = "private"


async def link_shorts(db: AsyncSession, pub: Publication) -> int:
    """FR-008-03: ролик повної серії → посилання в Shorts цієї серії (де порожньо)."""
    if pub.short_id or not pub.video_id:
        return 0
    rows = (await db.scalars(select(Short).where(
        Short.episode_id == pub.episode_id, Short.related_video == "",
        Short.source != "whole"))).all()
    for s in rows:
        s.related_video = m.youtube_url(pub.video_id)
    return len(rows)


async def finalize(db: AsyncSession, pub: Publication, prov, creds: dict) -> list[str]:
    """Після обробки: обкладинка і плейлист (кожне — один раз). Помилки не фатальні."""
    notes = []
    done = pub.remote or {}
    if pub.status in ("failed", "processing"):
        return notes
    if pub.thumbnail_asset_id and not done.get("thumbnail_set"):
        try:
            a = await db.get(Asset, pub.thumbnail_asset_id)
            await prov.set_thumbnail(creds, pub.video_id, await storage.aget(a.s3_key), a.mime)
            await record_quota(db, prov.name, "thumbnails.set", pub.id)
            done = {**done, "thumbnail_set": True}
        except PublishError as e:
            notes.append(f"Обкладинку не встановлено: {e}")
    if pub.playlist_id and not done.get("playlist_added"):
        try:
            await prov.add_to_playlist(creds, pub.video_id, pub.playlist_id)
            await record_quota(db, prov.name, "playlistItems.insert", pub.id)
            done = {**done, "playlist_added": True}
        except PublishError as e:
            notes.append(f"Не додано в плейлист: {e}")
    pub.remote = done
    if notes:
        pub.error = "; ".join(notes)
    return notes


async def refresh(db: AsyncSession, pub: Publication) -> Publication:
    """US-009-04: одне опитування статусу (1 одиниця квоти) + доробити обкладинку/плейлист."""
    if not pub.video_id:
        return pub
    acc, prov, creds = await connected(db)
    st = await prov.video_status(creds, pub.video_id)
    await record_quota(db, prov.name, "videos.list", pub.id)
    apply_remote(pub, st)
    await finalize(db, pub, prov, creds)
    save_creds(acc, creds)
    await link_shorts(db, pub)
    return pub


def upload_meta(pub: Publication) -> UploadMeta:
    return UploadMeta(
        title=m.fit_title(pub.title), description=m.fit_description(pub.description),
        tags=m.fit_tags(pub.tags or []), category_id=pub.category_id, language=pub.language,
        made_for_kids=bool(pub.made_for_kids), synthetic=bool(pub.synthetic),
        privacy="private" if pub.publish_at else pub.privacy,
        publish_at=as_utc(pub.publish_at).strftime("%Y-%m-%dT%H:%M:%SZ")
        if pub.publish_at else None)


@handler("publish.upload")
async def upload(db: AsyncSession, job: Job) -> dict:
    pub = await db.get(Publication, job.payload["publication_id"])
    if pub.status in DONE:
        raise ValueError("Це відео вже завантажено")
    found = await problems(db, pub)
    if found:  # FR-009-04: перелік причин
        raise ValueError("Публікацію заблоковано:\n• " + "\n• ".join(found))
    acc, prov, creds = await connected(db)
    asset_id, _ = await video_source(db, pub)
    video = await storage.aget((await db.get(Asset, asset_id)).s3_key)
    pub.video_asset_id, pub.status, pub.error, pub.progress = asset_id, "uploading", "", 0.0
    await db.commit()

    async def on_session(uri: str) -> None:
        pub.upload_session = uri
        await db.commit()

    last = [0.0]

    async def on_progress(done: int, total: int) -> None:
        frac = done / max(total, 1)
        if frac - last[0] >= 0.05 or done >= total:
            last[0] = frac
            pub.progress = round(frac, 3)
            job.progress = round(0.1 + 0.7 * frac, 3)
            await db.commit()

    try:
        video_id = await prov.upload(creds, video, upload_meta(pub), session=pub.upload_session,
                                     on_session=on_session, on_progress=on_progress)
    except PublishError as e:
        pub.status, pub.error = ("draft" if e.retryable else "failed"), str(e)
        if e.reason == "sessionExpired":
            pub.upload_session = ""
        save_creds(acc, creds)
        await db.commit()
        raise
    await record_quota(db, prov.name, "videos.insert", pub.id)
    pub.video_id, pub.upload_session, pub.status = video_id, "", "processing"
    save_creds(acc, creds)
    await db.commit()
    for i in range(POLL_TRIES):  # US-009-04: чекаємо на обробку
        st = await prov.video_status(creds, video_id)
        await record_quota(db, prov.name, "videos.list", pub.id)
        apply_remote(pub, st)
        job.progress = round(0.8 + 0.15 * (i + 1) / POLL_TRIES, 3)
        await db.commit()
        if pub.status != "processing":
            break
        await asyncio.sleep(POLL_S)
    notes = await finalize(db, pub, prov, creds)
    linked = await link_shorts(db, pub)
    save_creds(acc, creds)
    await db.commit()
    return {"video_id": video_id, "status": pub.status, "notes": notes, "shorts_linked": linked,
            "url": m.youtube_url(video_id, short=bool(pub.short_id))}


async def publish_problem(db: AsyncSession, episode_id: int) -> str | None:
    """Шлюз етапу «Публікація»: серія завантажена й опублікована або запланована."""
    pub = await db.scalar(select(Publication).where(
        Publication.episode_id == episode_id, Publication.short_id.is_(None),
        Publication.status.in_(DONE)).limit(1))
    return None if pub else "Серію ще не опубліковано й не заплановано на YouTube"
