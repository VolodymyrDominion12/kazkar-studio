"""Spec 003: репліки, каст, синтез, власні записи, дублі."""

import asyncio
import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import storage
from app.api.series import touch_stage
from app.jobs import handler
from app.ledger import store_result
from app.models import AudioClip, Character, Episode, Job, Line, Shot, VoiceCast
from app.pipeline.stages import Stage
from app.providers import registry
from app.providers.base import ProviderResult
from app.voice import audio
from app.voice.text import display_text, normalize
from app.voice.timing import ShotTiming, cues, shot_duration, to_srt

UPLOAD = "upload"
_SPEAKER_RE = re.compile(r"^\s*\**\s*([^:*\n]{1,60}?)\s*\**\s*:\s*\**\s*(.+)$")


# --- Репліки з таблиці шотів -----------------------------------------------------------

def parse_dialogue(dialogue: str, shot_chars: list[Character],
                   series_chars: list[Character]) -> list[tuple[Character | None, str]]:
    """«Ім'я: текст» → мовець з біблії; інакше перший герой шоту; інакше оповідач."""
    by_name = {c.name.casefold(): c for c in series_chars}
    default = shot_chars[0] if shot_chars else None
    out = []
    for raw in dialogue.splitlines():
        raw = raw.strip().strip("«»\"").strip()
        if not raw:
            continue
        m = _SPEAKER_RE.match(raw)
        if m and m.group(1).strip().casefold() in by_name:
            out.append((by_name[m.group(1).strip().casefold()], m.group(2).strip()))
        else:
            out.append((default, raw))
    return out


async def episode_lines(db: AsyncSession, episode_id: int) -> list[Line]:
    q = (select(Line).join(Shot, Line.shot_id == Shot.id).where(Shot.episode_id == episode_id)
         .order_by(Shot.order, Line.order, Line.id)
         .options(selectinload(Line.clips)))
    return list((await db.scalars(q)).all())


async def sync_lines(db: AsyncSession, ep: Episode) -> int:
    """Створює репліки для шотів, де є dialogue, але ще немає реплік."""
    shots = (await db.scalars(select(Shot).where(Shot.episode_id == ep.id)
                              .options(selectinload(Shot.characters)))).all()
    series_chars = (await db.scalars(select(Character)
                                     .where(Character.series_id == ep.series_id))).all()
    with_lines = set((await db.scalars(select(Line.shot_id).where(
        Line.shot_id.in_([s.id for s in shots])))).all()) if shots else set()
    created = 0
    for shot in shots:
        if shot.id in with_lines or not shot.dialogue.strip():
            continue
        for i, (char, text) in enumerate(parse_dialogue(shot.dialogue, shot.characters,
                                                        series_chars)):
            db.add(Line(shot_id=shot.id, character_id=char.id if char else None, text=text,
                        order=i))
            created += 1
    if created:
        await touch_stage(db, ep.id, Stage.VOICE)
    await db.flush()
    return created


# --- Голос -------------------------------------------------------------------------------

async def cast_for(db: AsyncSession, character_id: int | None) -> VoiceCast | None:
    if character_id is None:
        return None
    return await db.scalar(select(VoiceCast).where(VoiceCast.character_id == character_id))


def tts_for(cast: VoiceCast | None):
    """Явно обраний провайдер — строго; без касту — провайдер за замовчуванням."""
    if cast is None or not cast.provider:
        return registry.get("tts"), "", {}
    return registry.get_strict("tts", cast.provider), cast.voice_id, cast.settings or {}


async def recompute_shot_duration(db: AsyncSession, shot_id: int) -> None:
    """FR-003-02: голос задає тривалість шоту."""
    lines = (await db.scalars(select(Line).where(Line.shot_id == shot_id)
                              .order_by(Line.order, Line.id))).all()
    durs = [ln.duration_s for ln in lines if ln.duration_s]
    if durs:
        shot = await db.get(Shot, shot_id)
        shot.duration_s = shot_duration(durs)


async def _add_clip(db: AsyncSession, line: Line, result: ProviderResult, duration: float,
                    episode_id: int, job_id: int | None, prompt: str) -> AudioClip:
    clips = (await db.scalars(select(AudioClip).where(AudioClip.line_id == line.id))).all()
    take = max((c.take for c in clips), default=0) + 1
    asset = await store_result(
        db, key_prefix=f"episodes/{episode_id}/voice/line{line.id}_t{take}", kind="audio",
        result=result, prompt=prompt, shot_id=line.shot_id, episode_id=episode_id,
        job_id=job_id,
    )
    for c in clips:
        c.selected = False
    clip = AudioClip(asset_id=asset.id, line_id=line.id, take=take, selected=True,
                     duration_s=duration)
    db.add(clip)
    line.duration_s = duration
    await db.flush()
    await recompute_shot_duration(db, line.shot_id)
    await touch_stage(db, episode_id, Stage.VOICE)
    return clip


async def synthesize_line(db: AsyncSession, line: Line, episode_id: int,
                          job_id: int | None) -> list[str]:
    cast = await cast_for(db, line.character_id)
    if cast is not None and cast.provider == UPLOAD:
        raise ValueError("Ця репліка озвучується власним записом — завантажте файл")
    tts, voice_id, settings = tts_for(cast)
    norm = normalize(line.text, line.emotion, keep_tags=getattr(tts, "supports_tags", False))
    result = await tts.synthesize(norm.text, voice_id, settings=settings)
    try:
        duration = await asyncio.to_thread(audio.probe_duration, result.data)
    except audio.AudioError:
        if result.duration_s is None:
            raise
        duration = result.duration_s
    await _add_clip(db, line, result, duration, episode_id, job_id, prompt=norm.text)
    return norm.warnings


# --- Обробники задач --------------------------------------------------------------------

@handler("voice.synthesize_episode")
async def synthesize_episode(db: AsyncSession, job: Job) -> dict:
    """US-003-02: усі репліки серії одним кліком."""
    only_missing = bool(job.payload.get("only_missing", False))
    lines = await episode_lines(db, job.episode_id)
    done, skipped, warnings = 0, 0, []
    for i, line in enumerate(lines):
        cast = await cast_for(db, line.character_id)
        if (cast is not None and cast.provider == UPLOAD) or (only_missing and line.clips):
            skipped += 1
            continue
        for w in await synthesize_line(db, line, job.episode_id, job.id):
            warnings.append(f"«{line.text[:30]}»: {w}")
        done += 1
        job.progress = round(0.1 + 0.9 * (i + 1) / len(lines), 2)
        await db.commit()
    await db.commit()
    return {"synthesized": done, "skipped": skipped, "warnings": warnings}


@handler("voice.synthesize_line")
async def synthesize_one(db: AsyncSession, job: Job) -> dict:
    line = await db.get(Line, job.payload["line_id"])
    if line is None:
        raise LookupError("Репліку не знайдено")
    warnings = await synthesize_line(db, line, job.episode_id, job.id)
    await db.commit()
    return {"line_id": line.id, "duration_s": line.duration_s, "warnings": warnings}


@handler("voice.process_upload")
async def process_upload(db: AsyncSession, job: Job) -> dict:
    """US-003-03: свій запис → обрізана тиша + нормалізація гучності."""
    line = await db.get(Line, job.payload["line_id"])
    if line is None:
        raise LookupError("Репліку не знайдено")
    raw_key = job.payload["raw_key"]
    raw = await storage.aget(raw_key)
    cleaned = await asyncio.to_thread(audio.clean_recording, raw, job.payload.get("suffix", ""))
    duration = await asyncio.to_thread(audio.probe_duration, cleaned)
    result = ProviderResult(
        data=cleaned, mime="audio/wav", provider=UPLOAD, model="own-recording",
        params={"original": job.payload.get("filename", ""), "filter": audio.CLEAN_FILTER},
        license="own-recording", commercial_ok=True, duration_s=duration,
    )
    await _add_clip(db, line, result, duration, job.episode_id, job.id, prompt=line.text)
    await db.commit()
    await asyncio.to_thread(storage.delete, raw_key)
    return {"line_id": line.id, "duration_s": duration}


# --- Дублі й субтитри --------------------------------------------------------------------

async def select_take(db: AsyncSession, clip: AudioClip) -> None:
    line = await db.get(Line, clip.line_id)
    for c in (await db.scalars(select(AudioClip).where(AudioClip.line_id == line.id))).all():
        c.selected = c.id == clip.id
    line.duration_s = clip.duration_s
    await recompute_shot_duration(db, line.shot_id)
    shot = await db.get(Shot, line.shot_id)
    await touch_stage(db, shot.episode_id, Stage.VOICE)


async def episode_srt(db: AsyncSession, episode_id: int) -> str:
    """FR-003-05."""
    shots = (await db.scalars(select(Shot).where(Shot.episode_id == episode_id)
                              .order_by(Shot.order, Shot.id))).all()
    lines = await episode_lines(db, episode_id)
    by_shot: dict[int, list[Line]] = {}
    for ln in lines:
        by_shot.setdefault(ln.shot_id, []).append(ln)
    timings = [
        ShotTiming(s.duration_s, [(display_text(ln.text), ln.duration_s)
                                  for ln in by_shot.get(s.id, [])])
        for s in shots
    ]
    return to_srt(cues(timings))
