"""Єдиний інтерфейс (Jinja2 + HTMX). Сторінки беруть дані з тих самих моделей, що й REST API."""

import difflib
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import jobs
from app.api import assembly as assembly_api
from app.api import assets as assets_api
from app.api import bible as bible_api
from app.api import generation as generation_api
from app.api import ledger as ledger_api
from app.api import publish as publish_api
from app.api import script as script_api
from app.api import series as series_api
from app.api import shorts as shorts_api
from app.api import storyboard as storyboard_api
from app.api import voice as voice_api
from app.api.series import check_stage_artifacts, load_statuses, save_statuses, stages_out
from app.assembly import service as assembly_service
from app.db import get_session
from app.models import Asset, Character, Episode, Job, Location, Scene, ScriptVersion, Series
from app.pipeline import stages as pl
from app.schemas import (
    CharacterPatch,
    EditIn,
    FramesIn,
    GenerateIn,
    IdeaIn,
    LimitsIn,
    MoveIn,
    MusicGenerateIn,
    MusicIn,
    PortraitIn,
    PostIn,
    ProviderAccountPatch,
    RenderSettingsIn,
    SfxGenerateIn,
    SynthesizeIn,
    TestRunIn,
    TurnaroundIn,
    VoiceCastIn,
)
from app.script import service as script_service
from app.storyboard import service as storyboard_service

templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))
router = APIRouter(include_in_schema=False)

STYLE_PRESETS_UA = {
    "storybook_2d": "Книжкова 2D-ілюстрація",
    "claymation": "Пластилін / stop-motion",
    "cutout": "Паперова аплікація",
    "anime": "Аніме",
}

JOB_STATUS_UA = {"queued": "у черзі", "running": "виконується", "done": "готово",
                 "failed": "помилка", "needs_confirmation": "потрібне підтвердження витрат",
                 "cancelled": "скасовано"}
JOB_KIND_UA = {"script.generate": "Генерація сценарію", "shotlist.generate": "Розбивка на шоти",
               "script.age_check": "Перевірка вікової придатності",
               "voice.synthesize_episode": "Озвучка серії", "voice.synthesize_line": "Озвучка репліки",
               "voice.process_upload": "Обробка запису", "assets.portrait": "Портрет героя",
               "assets.turnaround": "Розгортка ракурсів", "assets.location": "Кадри локації",
               "storyboard.frames": "Кадри сторіборду", "storyboard.edit": "Правка кадру",
               "animatic.render": "Збірка аніматика", "generation.shots": "Генерація руху",
               "assembly.music": "Генерація музики", "assembly.sfx": "Фолі-звуки",
               "assembly.post": "Постобробка дублів", "assembly.render": "Фінальний рендер",
               "assembly.export": "Експорт у DaVinci Resolve", "shorts.render": "Рендер Short",
               "publish.suggest": "Метадані для YouTube", "publish.thumbnail": "Обкладинка",
               "publish.upload": "Завантаження на YouTube"}
BRANCH_UA = {"A": "A · діалог", "B": "B · рух", "C": "C · спокійний план"}

STATUS_TITLES_UA = {
    pl.Status.NOT_STARTED: "не розпочато",
    pl.Status.DRAFT: "чернетка",
    pl.Status.REVIEW: "на перевірці",
    pl.Status.APPROVED: "затверджено",
}


def _render(request: Request, name: str, ctx: dict):
    return templates.TemplateResponse(
        request, name,
        {"styles": STYLE_PRESETS_UA, "status_titles": STATUS_TITLES_UA,
         "job_status": JOB_STATUS_UA, "job_kinds": JOB_KIND_UA, "branches": BRANCH_UA, **ctx},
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
    templates_ = await assembly_service.templates_of(db, series_id)
    return _render(request, "series.html", {"s": s, "templates": templates_})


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
        if action == "approve":
            statuses = pl.approve(stage, statuses)
            await check_stage_artifacts(db, episode_id, stage)
        else:
            statuses = pl.reopen(stage, statuses)
        await save_statuses(db, episode_id, statuses)
    except pl.GateError as e:
        error = str(e)
    return _render(request, "_kanban.html", {"ep": ep, "stages": stages_out(statuses), "error": error})


# --- Spec 002: сценарій і таблиця шотів -------------------------------------------

def _diff_lines(a: str, b: str) -> list[tuple[str, str]]:
    out = []
    for line in difflib.unified_diff(a.splitlines(), b.splitlines(), lineterm="", n=2):
        if line.startswith(("---", "+++")):
            continue
        kind = {"+": "add", "-": "del", "@": "hunk"}.get(line[:1], "ctx")
        out.append((kind, line))
    return out


@router.get("/episodes/{episode_id}/script")
async def script_page(episode_id: int, request: Request, a: int | None = None,
                      b: int | None = None, db: AsyncSession = Depends(get_session)):
    ep = await _episode_or_404(db, episode_id)
    versions = (await db.scalars(select(ScriptVersion).where(ScriptVersion.episode_id == ep.id)
                                 .order_by(ScriptVersion.id.desc()))).all()
    by_id = {v.id: v for v in versions}
    diff = None
    if a in by_id and b in by_id:
        diff = _diff_lines(by_id[a].text_md, by_id[b].text_md)
    statuses = await load_statuses(db, episode_id)
    return _render(request, "script.html", {
        "ep": ep, "versions": versions, "current": versions[0] if versions else None,
        "diff": diff, "a": a, "b": b,
        "can_generate": pl.can_start(pl.Stage.SCRIPT, statuses),
        "script_status": statuses[pl.Stage.SCRIPT],
    })


@router.get("/episodes/{episode_id}/shots")
async def shots_page(episode_id: int, request: Request, db: AsyncSession = Depends(get_session)):
    ep = await _episode_or_404(db, episode_id)
    shots = await script_service.episode_shots(db, episode_id)
    scenes = (await db.scalars(select(Scene).where(Scene.episode_id == ep.id)
                               .order_by(Scene.number))).all()
    locations = {lo.id: lo.name for lo in (await db.scalars(
        select(Location).where(Location.series_id == ep.series_id))).all()}
    statuses = await load_statuses(db, episode_id)
    return _render(request, "shots.html", {
        "ep": ep, "shots": shots, "scenes": scenes, "locations": locations,
        "estimate": script_service.shots_estimate(shots),
        "can_generate": pl.can_start(pl.Stage.SHOTLIST, statuses),
        "shotlist_status": statuses[pl.Stage.SHOTLIST],
        "has_script": await script_service.latest_version(db, episode_id) is not None,
        "framings": ["wide", "medium", "close-up", "extreme close-up"],
    })


async def _job_or_error(request: Request, coro):
    """Запустити задачу через REST-обробник і повернути фрагмент прогресу або помилку."""
    try:
        job = await coro
    except HTTPException as e:
        return _render(request, "_job.html", {"job": None, "error": e.detail})
    return _render(request, "_job.html", {"job": job, "error": None})


@router.post("/episodes/{episode_id}/script/generate")
async def script_generate_ui(episode_id: int, request: Request, idea: str = Form(""),
                             db: AsyncSession = Depends(get_session),
                             runner: jobs.JobRunner = Depends(jobs.get_runner)):
    if len(idea.strip()) < 3:
        return _render(request, "_job.html", {"job": None, "error": "Опишіть ідею хоча б кількома словами"})
    return await _job_or_error(request, script_api.generate_script(
        episode_id, IdeaIn(idea=idea.strip()), db, runner))


@router.post("/episodes/{episode_id}/shots/generate")
async def shots_generate_ui(episode_id: int, request: Request,
                            db: AsyncSession = Depends(get_session),
                            runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, script_api.generate_shots(episode_id, None, db, runner))


@router.post("/script-versions/{version_id}/age-check")
async def age_check_ui(version_id: int, request: Request, db: AsyncSession = Depends(get_session),
                       runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, script_api.check_age(version_id, db, runner))


@router.get("/jobs/{job_id}/fragment")
async def job_fragment(job_id: int, request: Request, db: AsyncSession = Depends(get_session)):
    job = await db.get(Job, job_id)
    if not job:
        raise HTTPException(404)
    resp = _render(request, "_job.html", {"job": job, "error": None})
    if job.status == "done":
        resp.headers["HX-Refresh"] = "true"  # перемалювати сторінку з новими даними
    return resp


@router.post("/episodes/{episode_id}/shots/{shot_id}/move")
async def move_shot_ui(episode_id: int, shot_id: int, direction: str = Form(...),
                       db: AsyncSession = Depends(get_session)):
    """Кнопки ↑/↓: перенумерація без зміни кодів (FR-002-04)."""
    ids = [s.id for s in await script_service.episode_shots(db, episode_id)]
    if shot_id not in ids:
        raise HTTPException(404, "Шот не знайдено")
    i = ids.index(shot_id)
    j = i - 1 if direction == "up" else i + 1
    if 0 <= j < len(ids):
        ids[i], ids[j] = ids[j], ids[i]
        await script_service.reorder(db, episode_id, ids)
        await db.commit()
    return Response(headers={"HX-Refresh": "true"})


# --- Spec 003: озвучка ------------------------------------------------------------------

@router.get("/episodes/{episode_id}/voice")
async def voice_page(episode_id: int, request: Request, db: AsyncSession = Depends(get_session)):
    ep = await _episode_or_404(db, episode_id)
    lines = await voice_api.list_lines(episode_id, db)
    shots = await script_service.episode_shots(db, episode_id)
    by_shot: dict[int, list] = {}
    for ln in lines:
        by_shot.setdefault(ln.shot_id, []).append(ln)
    statuses = await load_statuses(db, episode_id)
    chars = (await db.scalars(select(Character).where(Character.series_id == ep.series_id)
                              .order_by(Character.id))).all()
    return _render(request, "voice.html", {
        "ep": ep, "shots": shots, "by_shot": by_shot, "lines": lines,
        "characters": {c.id: c.name for c in chars},
        "casts": await voice_api.list_casts(ep.series_id, db),
        "providers": await voice_api.voice_providers(),
        "can_voice": pl.can_start(pl.Stage.VOICE, statuses),
        "voice_status": statuses[pl.Stage.VOICE],
        "has_dialogue": any(s.dialogue.strip() for s in shots),
        "voiced_s": round(sum(ln.duration_s or 0 for ln in lines), 1),
        "noncommercial": [ln for ln in lines
                          if any(c.selected and not c.commercial_ok for c in ln.clips)],
    })


@router.post("/characters/{character_id}/voice-cast")
async def cast_ui(character_id: int, provider: str = Form("fake"), voice_id: str = Form(""),
                  stability: str = Form(""), speed: str = Form(""),
                  db: AsyncSession = Depends(get_session)):
    settings = {}
    for key, raw in (("stability", stability), ("speed", speed)):
        try:
            if raw.strip():
                settings[key] = float(raw.replace(",", "."))
        except ValueError:
            pass
    try:
        data = VoiceCastIn(provider=provider, voice_id=voice_id.strip(), settings=settings)
    except ValueError as e:
        raise HTTPException(422, "Невідомий провайдер голосу") from e
    await voice_api.set_cast(character_id, data, db)
    return Response(headers={"HX-Refresh": "true"})


@router.post("/episodes/{episode_id}/voice/synthesize")
async def voice_synthesize_ui(episode_id: int, request: Request, only_missing: str = Form(""),
                              db: AsyncSession = Depends(get_session),
                              runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, voice_api.synthesize_episode(
        episode_id, SynthesizeIn(only_missing=bool(only_missing)), db, runner))


@router.post("/lines/{line_id}/synthesize")
async def line_synthesize_ui(line_id: int, request: Request,
                             db: AsyncSession = Depends(get_session),
                             runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, voice_api.synthesize_line(line_id, db, runner))


@router.post("/lines/{line_id}/upload")
async def line_upload_ui(line_id: int, request: Request, file: UploadFile = File(...),
                         db: AsyncSession = Depends(get_session),
                         runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, voice_api.upload_recording(line_id, file, db, runner))


# --- Spec 004: картки персонажа й локації ---------------------------------------------

@router.get("/characters/{character_id}")
async def character_page(character_id: int, request: Request,
                         db: AsyncSession = Depends(get_session)):
    c = await db.get(Character, character_id)
    if not c:
        raise HTTPException(404, "Персонажа не знайдено")
    series = await db.get(Series, c.series_id)
    refs = await assets_api.character_refs(character_id, db)
    casts = {x.character_id: x for x in await voice_api.list_casts(series.id, db)}
    return _render(request, "character.html", {
        "c": c, "series": series, "refs": refs,
        "approved": [r for r in refs if r.approved],
        "dataset": await assets_api.dataset_check(character_id, db),
        "cast": casts.get(c.id), "models": await assets_api.image_models(),
    })


@router.post("/characters/{character_id}/card")
async def character_card_ui(character_id: int, name: str = Form(...), look_md: str = Form(""),
                            personality_md: str = Form(""), palette: str = Form(""),
                            db: AsyncSession = Depends(get_session)):
    colors = [p.strip() for p in palette.replace(";", ",").split(",") if p.strip()]
    colors = [x if x.startswith("#") else f"#{x}" for x in colors]
    try:
        data = CharacterPatch(name=name.strip(), look_md=look_md, personality_md=personality_md,
                              palette=colors)
    except ValueError as e:
        raise HTTPException(422, "Палітра: кольори у форматі #RRGGBB через кому") from e
    await bible_api.patch_character(character_id, data, db)
    return Response(headers={"HX-Refresh": "true"})


@router.get("/locations/{location_id}")
async def location_page(location_id: int, request: Request,
                        db: AsyncSession = Depends(get_session)):
    loc = await db.get(Location, location_id)
    if not loc:
        raise HTTPException(404, "Локацію не знайдено")
    return _render(request, "location.html", {
        "loc": loc, "series": await db.get(Series, loc.series_id),
        "refs": await assets_api.location_refs(location_id, db),
        "models": await assets_api.image_models(),
    })


@router.post("/characters/{character_id}/portrait")
async def portrait_ui(character_id: int, request: Request, variants: int = Form(4),
                      db: AsyncSession = Depends(get_session),
                      runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, assets_api.portrait(
        character_id, PortraitIn(variants=max(1, min(variants, 8))), db, runner))


@router.post("/characters/{character_id}/turnaround")
async def turnaround_ui(character_id: int, request: Request, base_ref_id: int = Form(...),
                        count: int = Form(10), db: AsyncSession = Depends(get_session),
                        runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, assets_api.turnaround(
        character_id, TurnaroundIn(base_ref_id=base_ref_id, count=max(1, min(count, 20))),
        db, runner))


@router.post("/locations/{location_id}/generate")
async def location_generate_ui(location_id: int, request: Request, variants: int = Form(4),
                               db: AsyncSession = Depends(get_session),
                               runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, assets_api.location_generate(
        location_id, PortraitIn(variants=max(1, min(variants, 8))), db, runner))


@router.post("/{owner}/{owner_id}/refs/upload")
async def ref_upload_ui(owner: str, owner_id: int, request: Request,
                        file: UploadFile = File(...), db: AsyncSession = Depends(get_session)):
    if owner not in ("characters", "locations"):
        raise HTTPException(404)
    upload = assets_api.upload_character_ref if owner == "characters" \
        else assets_api.upload_location_ref
    try:
        await upload(owner_id, file, db)
    except HTTPException as e:
        return _render(request, "_job.html", {"job": None, "error": e.detail})
    return Response(headers={"HX-Refresh": "true"})


# --- Spec 005: сторіборд і аніматик -----------------------------------------------------

@router.get("/episodes/{episode_id}/storyboard")
async def storyboard_page(episode_id: int, request: Request,
                          db: AsyncSession = Depends(get_session)):
    ep = await _episode_or_404(db, episode_id)
    shots = await script_service.episode_shots(db, episode_id)
    frames = await storyboard_api.list_frames(episode_id, db)
    by_shot: dict[int, list] = {}
    for f in frames:
        by_shot.setdefault(f.shot_id, []).append(f)
    statuses = await load_statuses(db, episode_id)
    music = await storyboard_service.latest_music(db, episode_id)
    return _render(request, "storyboard.html", {
        "ep": ep, "shots": shots, "by_shot": by_shot,
        "can_frames": pl.can_start(pl.Stage.STORYBOARD, statuses),
        "can_render": pl.can_start(pl.Stage.ANIMATIC, statuses),
        "storyboard_status": statuses[pl.Stage.STORYBOARD],
        "animatic_status": statuses[pl.Stage.ANIMATIC],
        "status": await storyboard_api.animatic_status(episode_id, db),
        "music": music, "music_name": (await _provenance_filename(db, music)) if music else "",
        "missing": [s.code for s in shots if not any(f.selected for f in by_shot.get(s.id, []))],
        "models": await assets_api.image_models(),
    })


async def _provenance_filename(db: AsyncSession, asset) -> str:
    from app.models import Provenance

    p = await db.get(Provenance, asset.id)
    return (p.params or {}).get("filename", "") if p else ""


@router.post("/episodes/{episode_id}/storyboard/frames")
async def frames_ui(episode_id: int, request: Request, variants: int = Form(3),
                    shot_id: int | None = Form(None), db: AsyncSession = Depends(get_session),
                    runner: jobs.JobRunner = Depends(jobs.get_runner)):
    data = FramesIn(variants=max(1, min(variants, 4)),
                    shot_ids=[shot_id] if shot_id else None)
    return await _job_or_error(request, storyboard_api.generate_frames(episode_id, data, db,
                                                                       runner))


@router.post("/frames/{frame_id}/edit")
async def frame_edit_ui(frame_id: int, request: Request, instruction: str = Form(""),
                        db: AsyncSession = Depends(get_session),
                        runner: jobs.JobRunner = Depends(jobs.get_runner)):
    if len(instruction.strip()) < 3:
        return _render(request, "_job.html", {"job": None,
                                              "error": "Опишіть правку, напр. «прибери чашку»"})
    return await _job_or_error(request, storyboard_api.edit_frame(
        frame_id, EditIn(instruction=instruction.strip()), db, runner))


@router.post("/episodes/{episode_id}/animatic/render")
async def render_ui(episode_id: int, request: Request, db: AsyncSession = Depends(get_session),
                    runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, storyboard_api.render_animatic(episode_id, None, db,
                                                                       runner))


@router.post("/episodes/{episode_id}/music")
async def music_ui(episode_id: int, request: Request, file: UploadFile = File(...),
                   db: AsyncSession = Depends(get_session)):
    try:
        await storyboard_api.upload_music(episode_id, file, db)
    except HTTPException as e:
        return _render(request, "_job.html", {"job": None, "error": e.detail})
    return Response(headers={"HX-Refresh": "true"})


@router.post("/episodes/{episode_id}/animatic/approve")
async def animatic_approve_ui(episode_id: int, request: Request,
                              db: AsyncSession = Depends(get_session)):
    """FR-005-04: «Затвердити аніматик» — той самий шлюз, що й у REST."""
    try:
        await series_api.approve_stage(episode_id, pl.Stage.ANIMATIC, db)
    except HTTPException as e:
        return _render(request, "_job.html", {"job": None, "error": e.detail})
    return Response(headers={"HX-Refresh": "true"})


# --- Spec 010: бюджет, налаштування, ліцензії ----------------------------------------

@router.get("/budget")
async def budget_page(request: Request, month: str | None = None,
                      db: AsyncSession = Depends(get_session)):
    if month and not (len(month) == 7 and month[4] == "-"):
        month = None
    summary = await ledger_api.budget_summary(month, db)
    series_titles = dict((await db.execute(select(Series.id, Series.title))).all())
    return _render(request, "budget.html", {
        "s": summary, "series_titles": series_titles,
        "multipliers": await ledger_api.take_multipliers(db),
        "pending": await ledger_api.list_jobs("needs_confirmation", 50, db),
    })


@router.post("/budget/limits")
async def limits_ui(monthly_limit_usd: str = Form(...), episode_limit_usd: str = Form(...),
                    db: AsyncSession = Depends(get_session)):
    try:
        data = LimitsIn(monthly_limit_usd=float(monthly_limit_usd.replace(",", ".")),
                        episode_limit_usd=float(episode_limit_usd.replace(",", ".")))
    except ValueError as e:
        raise HTTPException(422, "Ліміт — невід'ємне число") from e
    await ledger_api.set_limits(data, db)
    return Response(headers={"HX-Refresh": "true"})


@router.post("/jobs/{job_id}/confirm")
async def confirm_ui(job_id: int, request: Request, db: AsyncSession = Depends(get_session),
                     runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, ledger_api.confirm_job(job_id, db, runner))


@router.post("/jobs/{job_id}/cancel")
async def cancel_ui(job_id: int, request: Request, db: AsyncSession = Depends(get_session)):
    return await _job_or_error(request, ledger_api.cancel_job(job_id, db))


@router.get("/settings")
async def settings_page(request: Request, db: AsyncSession = Depends(get_session)):
    from app.providers import registry

    kinds = {k: registry.available(k) for k in ("llm", "tts", "image", "video", "publish")}
    return _render(request, "settings.html", {
        "accounts": await ledger_api.list_accounts(db), "available": kinds,
        "models": await assets_api.image_models(),
        "publish_account": await publish_api.account_out(db),
        "quota": await publish_api.quota(db),
        "publish_error": request.query_params.get("publish_error", ""),
    })


@router.post("/provider-accounts/{account_id}")
async def account_ui(account_id: int, plan: str = Form(""), commercial_ok: str = Form(""),
                     territory_restrictions: str = Form(""), notes: str = Form(""),
                     db: AsyncSession = Depends(get_session)):
    terr = [t.strip().upper() for t in territory_restrictions.replace(";", ",").split(",")
            if t.strip()]
    await ledger_api.patch_account(account_id, ProviderAccountPatch(
        plan=plan.strip(), commercial_ok=bool(commercial_ok), territory_restrictions=terr,
        notes=notes), db)
    return Response(headers={"HX-Refresh": "true"})


@router.get("/episodes/{episode_id}/ledger")
async def episode_ledger_page(episode_id: int, request: Request,
                              db: AsyncSession = Depends(get_session)):
    ep = await _episode_or_404(db, episode_id)
    return _render(request, "episode_ledger.html", {
        "ep": ep, "b": await ledger_api.episode_budget(episode_id, db),
        "lic": await ledger_api.license_check(episode_id, db),
    })


# --- Spec 006: генерація руху --------------------------------------------------------------

@router.get("/episodes/{episode_id}/generation")
async def generation_page(episode_id: int, request: Request,
                          db: AsyncSession = Depends(get_session)):
    ep = await _episode_or_404(db, episode_id)
    shots = await script_service.episode_shots(db, episode_id)
    takes = await generation_api.list_takes(episode_id, db)
    by_shot: dict[int, list] = {}
    for t in takes:
        by_shot.setdefault(t.shot_id, []).append(t)
    statuses = await load_statuses(db, episode_id)
    models = generation_api.video_models()
    return _render(request, "generation.html", {
        "ep": ep, "shots": shots, "by_shot": by_shot, "models": models,
        "can_generate": pl.can_start(pl.Stage.GENERATION, statuses),
        "generation_status": statuses[pl.Stage.GENERATION],
        "forecast": await generation_api.forecast(episode_id, None, 1, db),
        "spent": round(sum(t.cost_usd for t in takes), 2),
        "selected": sum(t.status == "selected" for t in takes),
        "active": [t for t in takes if t.status in ("queued", "running")],
    })


def _models_from_form(models: list[str]) -> list[str] | None:
    keys = [m for m in models if m]
    return keys[:3] or None


@router.post("/episodes/{episode_id}/generation/test")
async def generation_test_ui(episode_id: int, request: Request,
                             models: list[str] = Form(default=[]),
                             db: AsyncSession = Depends(get_session),
                             runner: jobs.JobRunner = Depends(jobs.get_runner)):
    keys = _models_from_form(models)
    if not keys:
        return _render(request, "_job.html", {"job": None, "error": "Оберіть 1–3 моделі"})
    return await _job_or_error(request, generation_api.test_three_shots(
        episode_id, TestRunIn(models=keys), db, runner))


@router.post("/episodes/{episode_id}/generation/run")
async def generation_run_ui(episode_id: int, request: Request, model: str = Form(""),
                            takes: int = Form(1), chain: str = Form(""),
                            native_audio: str = Form(""), seed: str = Form(""),
                            shot_id: int | None = Form(None),
                            db: AsyncSession = Depends(get_session),
                            runner: jobs.JobRunner = Depends(jobs.get_runner)):
    data = GenerateIn(shot_ids=[shot_id] if shot_id else None,
                      models=[model] if model else None, takes=max(1, min(takes, 4)),
                      chain=bool(chain), native_audio=bool(native_audio),
                      seed=int(seed) if seed.strip().lstrip("-").isdigit() else None)
    return await _job_or_error(request, generation_api.run_generation(episode_id, data, db,
                                                                      runner))


# --- Spec 007: монтаж ------------------------------------------------------------------------

async def _refresh_or_error(request: Request, coro):
    """Правка через REST-обробник: успіх → перемалювати сторінку, помилка → текст."""
    try:
        await coro
    except HTTPException as e:
        detail = e.detail if isinstance(e.detail, str) else "Некоректні дані"
        return _render(request, "_job.html", {"job": None, "error": detail})
    return Response(headers={"HX-Refresh": "true"})


def _num(value: str, default: float | None = None) -> float | None:
    try:
        return float(value.replace(",", "."))
    except (AttributeError, ValueError):
        return default


@router.get("/episodes/{episode_id}/assembly")
async def assembly_page(episode_id: int, request: Request,
                        db: AsyncSession = Depends(get_session)):
    ep = await _episode_or_404(db, episode_id)
    statuses = await load_statuses(db, episode_id)
    tl = await assembly_api.get_timeline(episode_id, db)
    status = await assembly_api.final_status(episode_id, db)
    music = (await db.scalars(select(Asset).where(
        Asset.kind == "music", Asset.s3_key.like(f"episodes/{episode_id}/music/%"))
        .order_by(Asset.id.desc()))).all()
    takes = await assembly_service.selected_takes(db, episode_id)
    return _render(request, "assembly.html", {
        "ep": ep, "tl": tl, "status": status, "music_assets": music,
        "can_edit": pl.can_start(pl.Stage.ASSEMBLY, statuses),
        "assembly_status": statuses[pl.Stage.ASSEMBLY],
        "generation_status": statuses[pl.Stage.GENERATION],
        "templates": await assembly_service.templates_of(db, ep.series_id),
        "post_ready": sum(1 for t in takes.values() if t.provider != "ffmpeg"),
        "post_done": sum(1 for t in takes.values() if t.post_asset_id),
        "fal": "fal" in registry_available("upscale"),
    })


def registry_available(kind: str) -> list[str]:
    from app.providers import registry

    return registry.available(kind)


@router.post("/episodes/{episode_id}/assembly/clip/{shot_id}")
async def clip_trim_ui(episode_id: int, shot_id: int, request: Request, in_s: str = Form("0"),
                       out_s: str = Form(""), db: AsyncSession = Depends(get_session)):
    from app.schemas import ClipTrimIn

    start, end = _num(in_s, 0.0), _num(out_s)
    if start is None or start < 0 or (end is not None and end <= start):
        return _render(request, "_job.html", {"job": None,
                                              "error": "Кінець має бути пізніше за початок"})
    return await _refresh_or_error(request, assembly_api.trim_clip(
        episode_id, shot_id, ClipTrimIn(in_s=start, out_s=end), db))


@router.post("/episodes/{episode_id}/assembly/clip/{shot_id}/move")
async def clip_move_ui(episode_id: int, shot_id: int, request: Request,
                       direction: str = Form(...), db: AsyncSession = Depends(get_session)):
    if direction not in ("up", "down"):
        raise HTTPException(422)
    return await _refresh_or_error(request, assembly_api.move_clip(
        episode_id, shot_id, MoveIn(direction=direction), db))


@router.post("/episodes/{episode_id}/assembly/reset")
async def timeline_reset_ui(episode_id: int, request: Request,
                            db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, assembly_api.reset_timeline(episode_id, db))


@router.post("/episodes/{episode_id}/assembly/music/generate")
async def music_generate_ui(episode_id: int, request: Request, prompt: str = Form(""),
                            instrumental: str = Form(""), db: AsyncSession = Depends(get_session),
                            runner: jobs.JobRunner = Depends(jobs.get_runner)):
    if len(prompt.strip()) < 3:
        return _render(request, "_job.html", {"job": None,
                                              "error": "Опишіть музику хоча б кількома словами"})
    return await _job_or_error(request, assembly_api.generate_music(
        episode_id, MusicGenerateIn(prompt=prompt.strip()[:500], instrumental=bool(instrumental)),
        db, runner))


@router.post("/episodes/{episode_id}/assembly/music/upload")
async def music_upload_ui(episode_id: int, request: Request, file: UploadFile = File(...),
                          db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, assembly_api.upload_music(episode_id, file, db))


@router.post("/episodes/{episode_id}/assembly/music")
async def music_set_ui(episode_id: int, request: Request, asset_id: str = Form(""),
                       volume: str = Form("0.25"), db: AsyncSession = Depends(get_session)):
    if not asset_id:
        return await _refresh_or_error(request, assembly_api.remove_music(episode_id, db))
    vol = min(max(_num(volume, 0.25), 0.0), 1.5)
    return await _refresh_or_error(request, assembly_api.set_music(
        episode_id, MusicIn(asset_id=int(asset_id), volume=vol), db))


@router.post("/episodes/{episode_id}/assembly/sfx/{shot_id}/generate")
async def sfx_generate_ui(episode_id: int, shot_id: int, request: Request,
                          prompt: str = Form(""), db: AsyncSession = Depends(get_session),
                          runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, assembly_api.generate_sfx(
        episode_id, shot_id, SfxGenerateIn(prompt=prompt.strip()[:500]), db, runner))


@router.post("/episodes/{episode_id}/assembly/sfx/{shot_id}/upload")
async def sfx_upload_ui(episode_id: int, shot_id: int, request: Request,
                        file: UploadFile = File(...), db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, assembly_api.upload_sfx(episode_id, shot_id, file,
                                                                    db))


@router.post("/episodes/{episode_id}/assembly/sfx/{shot_id}/remove")
async def sfx_remove_ui(episode_id: int, shot_id: int, request: Request,
                        db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, assembly_api.remove_sfx(episode_id, shot_id, db))


@router.post("/episodes/{episode_id}/assembly/post")
async def post_ui(episode_id: int, request: Request, upscale: str = Form(""),
                  interpolate: str = Form(""), deflicker: str = Form(""),
                  db: AsyncSession = Depends(get_session),
                  runner: jobs.JobRunner = Depends(jobs.get_runner)):
    try:
        data = PostIn(upscale=upscale or None, interpolate=interpolate or None,
                      deflicker=bool(deflicker))
    except ValueError:
        return _render(request, "_job.html", {"job": None, "error": "Невідомий провайдер"})
    return await _job_or_error(request, assembly_api.postprocess(episode_id, data, db, runner))


@router.post("/episodes/{episode_id}/assembly/settings")
async def render_settings_ui(episode_id: int, request: Request, grain: str = Form("4"),
                             lut: str = Form(""), db: AsyncSession = Depends(get_session)):
    g = int(min(max(_num(grain, 4) or 0, 0), 20))
    return await _refresh_or_error(request, assembly_api.render_settings(
        episode_id, RenderSettingsIn(grain=g, lut=bool(lut)), db))


@router.post("/episodes/{episode_id}/assembly/render")
async def final_render_ui(episode_id: int, request: Request,
                          db: AsyncSession = Depends(get_session),
                          runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, assembly_api.render_final(episode_id, db, runner))


@router.post("/episodes/{episode_id}/assembly/export")
async def export_ui(episode_id: int, request: Request, db: AsyncSession = Depends(get_session),
                    runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, assembly_api.export(episode_id, db, runner))


@router.post("/episodes/{episode_id}/assembly/approve")
async def assembly_approve_ui(episode_id: int, request: Request,
                              db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, series_api.approve_stage(
        episode_id, pl.Stage.ASSEMBLY, db))


@router.post("/series/{series_id}/templates/{kind}")
async def template_upload_ui(series_id: int, kind: str, request: Request,
                             file: UploadFile = File(...), duration_s: str = Form(""),
                             db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, assembly_api.upload_template(
        series_id, kind, file, _num(duration_s), db))


@router.post("/series/{series_id}/templates/{kind}/delete")
async def template_delete_ui(series_id: int, kind: str, request: Request,
                             db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, assembly_api.delete_template(series_id, kind, db))


# --- Spec 008: Shorts ------------------------------------------------------------------------

@router.get("/episodes/{episode_id}/shorts")
async def shorts_page(episode_id: int, request: Request, db: AsyncSession = Depends(get_session)):
    from app.models import Shot

    ep = await _episode_or_404(db, episode_id)
    statuses = await load_statuses(db, episode_id)
    data = await shorts_api.shorts_out(db, ep)
    shots = (await db.scalars(select(Shot).where(Shot.episode_id == episode_id)
                              .order_by(Shot.order))).all()
    await db.commit()
    return _render(request, "shorts.html", {
        "ep": ep, "data": data, "shots": shots,
        "can_edit": pl.can_start(pl.Stage.SHORTS, statuses),
        "shorts_status": statuses[pl.Stage.SHORTS],
        "assembly_status": statuses[pl.Stage.ASSEMBLY],
    })


@router.post("/episodes/{episode_id}/shorts/suggest")
async def shorts_suggest_ui(episode_id: int, request: Request,
                            db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, shorts_api.suggest_shorts(episode_id, db))


@router.post("/episodes/{episode_id}/shorts/new")
async def short_new_ui(episode_id: int, request: Request, start_s: str = Form(""),
                       end_s: str = Form(""), title: str = Form(""),
                       db: AsyncSession = Depends(get_session)):
    from app.schemas import ShortIn

    start, end = _num(start_s), _num(end_s)
    if start is None or end is None or start < 0 or end <= start:
        return _render(request, "_job.html", {"job": None,
                                              "error": "Кінець має бути пізніше за початок"})
    return await _refresh_or_error(request, shorts_api.create_short(
        episode_id, ShortIn(title=title.strip()[:200], start_s=start, end_s=end), db))


@router.post("/shorts/{short_id}/edit")
async def short_edit_ui(short_id: int, request: Request, title: str = Form(""),
                        start_s: str = Form(""), end_s: str = Form(""),
                        subtitles: str = Form(""), endcard_text: str = Form(""),
                        endcard_s: str = Form("3"), related_video: str = Form(""),
                        t: list[str] = Form(default=[]), x: list[str] = Form(default=[]),
                        db: AsyncSession = Depends(get_session)):
    """US-008-02: вікно, ключі кропу (x у %), субтитри, плашка, посилання на повну серію."""
    from app.schemas import CropKey, ShortPatch

    start, end = _num(start_s), _num(end_s)
    if start is None or end is None or start < 0 or end <= start:
        return _render(request, "_job.html", {"job": None,
                                              "error": "Кінець має бути пізніше за початок"})
    keys = []
    for tv, xv in zip(t, x, strict=False):
        tt, xx = _num(tv), _num(xv)
        if tt is not None and xx is not None:
            keys.append(CropKey(t=max(tt, 0), x=min(max(xx, 0), 100) / 100))
    data = ShortPatch(title=title.strip()[:200], start_s=start, end_s=end,
                      subtitles=bool(subtitles), endcard_text=endcard_text.strip()[:200],
                      endcard_s=min(max(_num(endcard_s, 3.0) or 0, 0), 10),
                      related_video=related_video.strip()[:200], crop=keys)
    return await _refresh_or_error(request, shorts_api.patch_short(short_id, data, db))


@router.post("/shorts/{short_id}/render")
async def short_render_ui(short_id: int, request: Request, db: AsyncSession = Depends(get_session),
                          runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, shorts_api.render(short_id, db, runner))


@router.post("/shorts/{short_id}/delete")
async def short_delete_ui(short_id: int, request: Request,
                          db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, shorts_api.delete_short(short_id, db))


@router.post("/shots/{shot_id}/favorite")
async def favorite_ui(shot_id: int, request: Request, favorite: str = Form(""),
                      db: AsyncSession = Depends(get_session)):
    from app.schemas import FavoriteIn

    return await _refresh_or_error(request, shorts_api.favorite(
        shot_id, FavoriteIn(favorite=bool(favorite)), db))


@router.post("/episodes/{episode_id}/shorts/approve")
async def shorts_approve_ui(episode_id: int, request: Request,
                            db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, series_api.approve_stage(
        episode_id, pl.Stage.SHORTS, db))


@router.post("/series/{series_id}/subtitle-style")
async def subtitle_style_ui(series_id: int, request: Request,
                            db: AsyncSession = Depends(get_session)):
    """FR-008-02: стиль субтитрів серіалу (порожнє поле — типове значення)."""
    from pydantic import ValidationError

    from app.schemas import SeriesPatch

    form = await request.form()
    style = {}
    for key in ("font", "color", "outline_color", "banner_color", "banner_bg"):
        if str(form.get(key, "")).strip():
            style[key] = str(form[key]).strip()
    for key in ("size", "outline", "banner_size"):
        v = _num(str(form.get(key, "")))
        if v is not None:
            style[key] = int(v)
    style["bold"] = bool(form.get("bold"))
    try:
        data = SeriesPatch(subtitle_style=style)
    except ValidationError:
        return _render(request, "_job.html", {"job": None,
                                              "error": "Перевірте стиль: кольори #RRGGBB, "
                                                       "розмір 24–160"})
    return await _refresh_or_error(request, series_api.patch_series(series_id, data, db))


# --- Spec 009: публікація ----------------------------------------------------------------------

@router.get("/episodes/{episode_id}/publish")
async def publish_page(episode_id: int, request: Request, db: AsyncSession = Depends(get_session)):
    from app.models import Publication, Short

    ep = await _episode_or_404(db, episode_id)
    statuses = await load_statuses(db, episode_id)
    pubs = await publish_api.list_publications(episode_id, db)
    used = {p.short_id for p in pubs if p.short_id}
    shorts = (await db.scalars(select(Short).where(Short.episode_id == episode_id,
                                                   Short.asset_id.is_not(None))
                               .order_by(Short.id))).all()
    titles = {s.id: s.title for s in shorts}
    has_episode_pub = await db.scalar(select(Publication.id).where(
        Publication.episode_id == episode_id, Publication.short_id.is_(None)).limit(1))
    await db.commit()
    return _render(request, "publish.html", {
        "ep": ep, "pubs": pubs, "free_shorts": [s for s in shorts if s.id not in used],
        "short_titles": titles, "has_episode_pub": bool(has_episode_pub),
        "account": await publish_api.account_out(db), "quota": await publish_api.quota(db),
        "can_publish": pl.can_start(pl.Stage.PUBLISH, statuses),
        "publish_status": statuses[pl.Stage.PUBLISH],
        "assembly_status": statuses[pl.Stage.ASSEMBLY],
    })


@router.post("/episodes/{episode_id}/publish/new")
async def publication_new_ui(episode_id: int, request: Request, short_id: str = Form(""),
                             db: AsyncSession = Depends(get_session)):
    from app.schemas import PublicationIn

    data = PublicationIn(short_id=int(short_id)) if short_id.isdigit() else None
    return await _refresh_or_error(request, publish_api.create_publication(episode_id, data, db))


def _yes_no(value: str) -> bool | None:
    return {"yes": True, "no": False}.get(value)


@router.post("/publications/{publication_id}/edit")
async def publication_edit_ui(publication_id: int, request: Request, title: str = Form(""),
                              description: str = Form(""), tags: str = Form(""),
                              made_for_kids: str = Form(""), synthetic: str = Form(""),
                              privacy: str = Form("private"), publish_at: str = Form(""),
                              playlist_id: str = Form(""),
                              db: AsyncSession = Depends(get_session)):
    """US-009-02/03, FR-009-02/03/05: незаповнений вибір «для дітей» лишається порожнім."""
    from datetime import datetime

    from pydantic import ValidationError

    from app.schemas import PublicationPatch

    when = None
    if publish_at.strip():
        try:
            when = datetime.fromisoformat(publish_at.strip())
        except ValueError:
            return _render(request, "_job.html", {"job": None, "error": "Некоректна дата"})
    try:
        data = PublicationPatch(
            title=title.strip()[:200], description=description,
            tags=[t.strip() for t in tags.split(",") if t.strip()][:60],
            privacy=privacy if privacy in ("private", "unlisted", "public") else "private",
            publish_at=when, clear_publish_at=when is None, playlist_id=playlist_id.strip())
    except ValidationError:
        return _render(request, "_job.html", {"job": None, "error": "Перевірте поля"})
    if _yes_no(made_for_kids) is not None:
        data.made_for_kids = _yes_no(made_for_kids)
    if _yes_no(synthetic) is not None:
        data.synthetic = _yes_no(synthetic)
    return await _refresh_or_error(request, publish_api.patch_publication(publication_id, data,
                                                                          db))


@router.post("/publications/{publication_id}/suggest")
async def publication_suggest_ui(publication_id: int, request: Request,
                                 db: AsyncSession = Depends(get_session),
                                 runner: jobs.JobRunner = Depends(jobs.get_runner)):
    return await _job_or_error(request, publish_api.suggest(publication_id, db, runner))


@router.post("/publications/{publication_id}/thumb-frame")
async def thumb_frame_ui(publication_id: int, request: Request, at_s: str = Form("1"),
                         db: AsyncSession = Depends(get_session)):
    from app.schemas import ThumbFrameIn

    return await _refresh_or_error(request, publish_api.thumbnail_frame(
        publication_id, ThumbFrameIn(at_s=max(_num(at_s, 1.0) or 0, 0)), db))


@router.post("/publications/{publication_id}/thumb-upload")
async def thumb_upload_ui(publication_id: int, request: Request, file: UploadFile = File(...),
                          db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, publish_api.thumbnail_upload(publication_id, file,
                                                                         db))


@router.post("/publications/{publication_id}/thumb-generate")
async def thumb_generate_ui(publication_id: int, request: Request, prompt: str = Form(""),
                            db: AsyncSession = Depends(get_session),
                            runner: jobs.JobRunner = Depends(jobs.get_runner)):
    from app.schemas import ThumbGenerateIn

    return await _job_or_error(request, publish_api.thumbnail_generate(
        publication_id, ThumbGenerateIn(prompt=prompt.strip()[:500]), db, runner))


@router.post("/publications/{publication_id}/publish")
async def publication_publish_ui(publication_id: int, request: Request,
                                 db: AsyncSession = Depends(get_session),
                                 runner: jobs.JobRunner = Depends(jobs.get_runner)):
    try:
        job = await publish_api.publish(publication_id, db, runner)
    except HTTPException as e:
        if isinstance(e.detail, dict):  # FR-009-04: перелік причин
            return _render(request, "_job.html", {
                "job": None, "error": e.detail["message"] + ": " + "; ".join(
                    e.detail["problems"])})
        return _render(request, "_job.html", {"job": None, "error": e.detail})
    return _render(request, "_job.html", {"job": job, "error": None})


@router.post("/publications/{publication_id}/refresh")
async def publication_refresh_ui(publication_id: int, request: Request,
                                 db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, publish_api.refresh(publication_id, db))


@router.post("/publications/{publication_id}/delete")
async def publication_delete_ui(publication_id: int, request: Request,
                                db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, publish_api.delete_publication(publication_id, db))


@router.get("/publish/playlists-options")
async def playlists_options_ui(request: Request, selected: str = "",
                               db: AsyncSession = Depends(get_session)):
    from markupsafe import escape  # назви плейлистів приходять ззовні

    try:
        items = await publish_api.playlists(db)
    except HTTPException as e:
        return Response(f'<option value="">⚠️ {escape(e.detail)}</option>',
                        media_type="text/html")
    opts = ['<option value="">— без плейлиста —</option>'] + [
        f'<option value="{escape(p["id"])}"{" selected" if p["id"] == selected else ""}>'
        f'{escape(p["title"])}</option>' for p in items]
    return Response("".join(opts), media_type="text/html")


@router.post("/publish/disconnect")
async def publish_disconnect_ui(request: Request, db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, publish_api.disconnect(db))


@router.post("/episodes/{episode_id}/publish/approve")
async def publish_approve_ui(episode_id: int, request: Request,
                             db: AsyncSession = Depends(get_session)):
    return await _refresh_or_error(request, series_api.approve_stage(
        episode_id, pl.Stage.PUBLISH, db))
