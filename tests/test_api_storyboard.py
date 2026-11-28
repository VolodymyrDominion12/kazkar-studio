"""Spec 005 через HTTP: кадри, правки, аніматик (справжній FFmpeg), шлюз затвердження."""

import pytest
from sqlalchemy import select

from app.main import app
from app.models import Provenance, Render
from app.pipeline.stages import Stage
from app.storyboard.render import probe_video
from app.voice.audio import tone_wav


async def approve(client, ep, *stages):
    for s in stages:
        r = await client.post(f"/api/v1/episodes/{ep}/stages/{s}/approve")
        assert r.status_code == 200, (s, r.text)


async def status(client, ep, stage):
    stages = (await client.get(f"/api/v1/episodes/{ep}/stages")).json()
    return next(s for s in stages if s["stage"] == stage)


@pytest.fixture
async def ready(client, series):
    """Серія на 12 с, затверджена до сторіборду: шоти (FakeLLM), озвучка (FakeTTS), еталон героя."""
    sid = series["id"]
    ep = (await client.post(f"/api/v1/series/{sid}/episodes",
                            json={"title": "Коротка", "target_duration_s": 12})).json()["id"]
    hedge = (await client.post(f"/api/v1/series/{sid}/characters",
                               json={"name": "Їжачок", "look_md": "руда шапочка"})).json()
    await client.post(f"/api/v1/series/{sid}/locations", json={"name": "Нора під дубом"})
    job = (await client.post(f"/api/v1/characters/{hedge['id']}/portrait",
                             json={"variants": 1})).json()
    await client.patch(f"/api/v1/refs/{job['result']['created'][0]}", json={"approved": True})
    await client.post(f"/api/v1/episodes/{ep}/script/versions", json={"text_md": "Сцена"})
    await approve(client, ep, Stage.WORLD, Stage.SCRIPT)
    await client.post(f"/api/v1/episodes/{ep}/shots/generate")
    await approve(client, ep, Stage.SHOTLIST)
    await client.post(f"/api/v1/episodes/{ep}/lines/sync")
    await client.post(f"/api/v1/episodes/{ep}/voice/synthesize")
    await approve(client, ep, Stage.VOICE, Stage.ASSETS)
    shots = (await client.get(f"/api/v1/episodes/{ep}/shots")).json()["shots"]
    return {"ep": ep, "shots": shots, "hedge": hedge}


async def test_frames_require_assets_stage(client, episode):
    r = await client.post(f"/api/v1/episodes/{episode['id']}/storyboard/frames")
    assert r.status_code == 409


async def test_generate_frames_with_refs(client, ready):  # US-005-01, FR-005-01
    ep = ready["ep"]
    job = (await client.post(f"/api/v1/episodes/{ep}/storyboard/frames",
                             json={"variants": 3})).json()
    assert job["status"] == "done", job
    assert job["result"]["frames"] == 9
    frames = (await client.get(f"/api/v1/episodes/{ep}/frames")).json()
    per_shot = {}
    for f in frames:
        per_shot.setdefault(f["shot_id"], []).append(f)
    assert all(len(v) == 3 for v in per_shot.values())
    assert all([f["selected"] for f in v] == [True, False, False] for v in per_shot.values())
    assert (await status(client, ep, Stage.STORYBOARD))["status"] == "draft"

    # Шот із героєм: у промпті фіксовані деталі, у журналі — референс героя (APPROVED_REFS)
    hero_shot = ready["shots"][1]["id"]
    async with app.state.test_sessions() as db:
        provs = (await db.scalars(select(Provenance).where(Provenance.shot_id == hero_shot)
                                  .where(Provenance.prompt.like("%Action:%")))).all()
    assert provs and "руда шапочка" in provs[0].prompt and len(provs[0].ref_asset_ids) == 1

    img = await client.get(f"/api/v1/frames/{frames[0]['id']}/file")
    assert img.content[:4] == b"\x89PNG"

    # Повторний запуск лише для одного шоту додає варіанти й не змінює обраний кадр
    first = ready["shots"][0]["id"]
    await client.post(f"/api/v1/episodes/{ep}/storyboard/frames",
                      json={"shot_ids": [first], "variants": 1})
    mine = [f for f in (await client.get(f"/api/v1/episodes/{ep}/frames")).json()
            if f["shot_id"] == first]
    assert [f["variant"] for f in mine] == [1, 2, 3, 4] and mine[0]["selected"]


async def test_select_and_edit_frame(client, ready):  # US-005-02
    ep = ready["ep"]
    await client.post(f"/api/v1/episodes/{ep}/storyboard/frames", json={"variants": 2})
    frames = (await client.get(f"/api/v1/episodes/{ep}/frames")).json()
    second = frames[1]
    assert (await client.post(f"/api/v1/frames/{second['id']}/select")).json()["selected"]

    job = (await client.post(f"/api/v1/frames/{second['id']}/edit",
                             json={"instruction": "прибери чашку"})).json()
    assert job["status"] == "done", job
    mine = [f for f in (await client.get(f"/api/v1/episodes/{ep}/frames")).json()
            if f["shot_id"] == second["shot_id"]]
    edited = mine[-1]
    assert edited["edit_of"] == second["id"] and edited["instruction"] == "прибери чашку"
    assert edited["selected"] and sum(f["selected"] for f in mine) == 1
    assert (await client.post(f"/api/v1/frames/{second['id']}/edit",
                              json={"instruction": "x"})).status_code == 422


async def test_animatic_render_and_gate(client, ready):  # US-005-03..04, FR-005-02..04
    ep = ready["ep"]
    assert (await client.post(f"/api/v1/episodes/{ep}/animatic/render")).status_code == 409

    await client.post(f"/api/v1/episodes/{ep}/storyboard/frames", json={"variants": 1})
    await approve(client, ep, Stage.STORYBOARD)
    music = await client.post(f"/api/v1/episodes/{ep}/music",
                              files={"file": ("draft.wav", tone_wav(1.0, freq=110))})
    assert music.status_code == 201

    # Без рендеру затвердити аніматик не можна
    r = await client.post(f"/api/v1/episodes/{ep}/stages/animatic/approve")
    assert r.status_code == 409 and "зберіть аніматик" in r.json()["detail"]

    job = (await client.post(f"/api/v1/episodes/{ep}/animatic/render")).json()
    assert job["status"] == "done", job
    total = sum(s["duration_s"] for s in
                (await client.get(f"/api/v1/episodes/{ep}/shots")).json()["shots"])
    assert job["result"]["duration_s"] == pytest.approx(total, abs=0.05)
    assert job["result"]["warnings"] == []

    [render] = (await client.get(f"/api/v1/episodes/{ep}/renders")).json()
    video = await client.get(f"/api/v1/renders/{render['id']}/file")
    info = probe_video(video.content)
    assert (info["width"], info["height"]) == (1280, 720) and info["has_audio"]
    assert info["duration_s"] == pytest.approx(total, abs=0.15)

    # FR-005-03: шот гілки C з кадром позначено готовим фінальним планом
    branch_c = [s["id"] for s in ready["shots"] if s["branch"] == "C"]
    assert render["final_ready"] == branch_c
    async with app.state.test_sessions() as db:
        r_row = await db.get(Render, render["id"])
        assert len(r_row.settings["segments"]) == len(ready["shots"])
        assert r_row.settings["music_asset_id"] == music.json()["asset_id"]

    st = (await client.get(f"/api/v1/episodes/{ep}/animatic/status")).json()
    assert st["can_approve"] is True
    await approve(client, ep, Stage.ANIMATIC)
    assert (await status(client, ep, Stage.GENERATION))["can_start"] is True  # FR-005-04


async def test_stale_animatic_cannot_be_approved(client, ready):
    ep = ready["ep"]
    await client.post(f"/api/v1/episodes/{ep}/storyboard/frames", json={"variants": 2})
    await approve(client, ep, Stage.STORYBOARD)
    await client.post(f"/api/v1/episodes/{ep}/animatic/render")
    frames = (await client.get(f"/api/v1/episodes/{ep}/frames")).json()
    other = next(f for f in frames if not f["selected"])
    await client.post(f"/api/v1/frames/{other['id']}/select")  # змінили кадр після збірки
    assert (await status(client, ep, Stage.STORYBOARD))["status"] == "draft"
    await approve(client, ep, Stage.STORYBOARD)  # сторіборд знову затверджено, аніматик — ні
    st = (await client.get(f"/api/v1/episodes/{ep}/animatic/status")).json()
    assert st["can_approve"] is False and "застарів" in st["problem"]
    r = await client.post(f"/episodes/{ep}/stages/animatic/approve")  # і через канбан
    assert "застарів" in r.text


async def test_missing_frames_render_placeholders(client, ready):
    ep = ready["ep"]
    await approve(client, ep, Stage.STORYBOARD)  # без кадрів
    job = (await client.post(f"/api/v1/episodes/{ep}/animatic/render")).json()
    assert job["status"] == "done"
    assert len(job["result"]["warnings"]) == len(ready["shots"])
    assert "плейсхолдер" in job["result"]["warnings"][0]


async def test_music_upload_validation(client, episode):
    r = await client.post(f"/api/v1/episodes/{episode['id']}/music",
                          files={"file": ("x.txt", b"hi")})
    assert r.status_code == 415
