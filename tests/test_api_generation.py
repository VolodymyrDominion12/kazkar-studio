"""Spec 006 через HTTP (Fake-провайдери, справжній FFmpeg): маршрутизатор, дублі, шлюз, бюджет."""

import pytest
from sqlalchemy import select

from app.main import app
from app.models import Provenance, Take
from app.pipeline.stages import Stage
from app.storyboard.render import probe_video


async def approve(client, ep, *stages):
    for s in stages:
        r = await client.post(f"/api/v1/episodes/{ep}/stages/{s}/approve")
        assert r.status_code == 200, (s, r.text)


async def build(client, series, *, animatic_approved: bool = True) -> dict:
    sid = series["id"]
    hedge = (await client.post(f"/api/v1/series/{sid}/characters",
                               json={"name": "Їжачок", "personality_md": "підстрибом"})).json()
    job = (await client.post(f"/api/v1/characters/{hedge['id']}/portrait",
                             json={"variants": 1})).json()
    await client.patch(f"/api/v1/refs/{job['result']['created'][0]}", json={"approved": True})
    ep = (await client.post(f"/api/v1/series/{sid}/episodes",
                            json={"title": "Рух", "target_duration_s": 9})).json()["id"]
    await client.post(f"/api/v1/episodes/{ep}/script/versions", json={"text_md": "Сцена"})
    await approve(client, ep, Stage.WORLD, Stage.SCRIPT)
    await client.post(f"/api/v1/episodes/{ep}/shots/generate")
    await approve(client, ep, Stage.SHOTLIST)
    await client.post(f"/api/v1/episodes/{ep}/lines/sync")
    await client.post(f"/api/v1/episodes/{ep}/voice/synthesize")
    await approve(client, ep, Stage.VOICE, Stage.ASSETS)
    await client.post(f"/api/v1/episodes/{ep}/storyboard/frames", json={"variants": 1})
    await approve(client, ep, Stage.STORYBOARD)
    await client.post(f"/api/v1/episodes/{ep}/animatic/render")
    if animatic_approved:
        await approve(client, ep, Stage.ANIMATIC)
    shots = (await client.get(f"/api/v1/episodes/{ep}/shots")).json()["shots"]
    return {"ep": ep, "shots": {s["branch"]: s for s in shots}}


@pytest.fixture
async def ready(client, series):
    return await build(client, series)


async def test_paid_generation_blocked_until_animatic_approved(client, series):  # ст. 5
    data = await build(client, series, animatic_approved=False)
    ep = data["ep"]
    for url, body in ((f"/api/v1/episodes/{ep}/generation/run", {}),
                      (f"/api/v1/episodes/{ep}/generation/test", {"models": ["fake"]})):
        r = await client.post(url, json=body)
        assert r.status_code == 409 and "Аніматик" in r.json()["detail"]


async def test_router_a_b_c(client, ready):  # FR-006-01, US-006-02, US-006-04
    ep = ready["ep"]
    job = (await client.post(f"/api/v1/episodes/{ep}/generation/run")).json()
    assert job["status"] == "done", job
    assert job["result"]["takes"] == 3 and job["result"]["failed"] == 0
    takes = {t["branch"]: t for t in (await client.get(f"/api/v1/episodes/{ep}/takes")).json()}

    c = takes["C"]  # гілка C — сегмент аніматика, $0, одразу обраний (FR-005-03)
    assert (c["provider"], c["status"], c["cost_usd"]) == ("ffmpeg", "selected", 0.0)

    b = takes["B"]
    assert b["provider"] == "fake" and b["status"] == "done"
    assert b["cost_usd"] == pytest.approx(ready["shots"]["B"]["duration_s"] * 0.10)
    assert b["params"]["native_audio"] is False  # FR-006-02
    video = await client.get(f"/api/v1/takes/{b['id']}/file")
    info = probe_video(video.content)
    assert (info["width"], info["height"]) == (1280, 720)

    a = takes["A"]  # діалог → ліпсінк з озвучкою шоту
    assert a["model"] == "fake-lipsync" and a["status"] == "done"
    assert probe_video((await client.get(f"/api/v1/takes/{a['id']}/file")).content)["has_audio"]
    async with app.state.test_sessions() as db:
        prov = await db.get(Provenance, (await db.get(Take, a["id"])).asset_id)
    assert len(prov.ref_asset_ids) == 2  # кадр сторіборду + дубль озвучки

    # повторний запуск серії генерує лише шоти без обраного дубля (C уже обрано)
    job2 = (await client.post(f"/api/v1/episodes/{ep}/generation/run")).json()
    assert job2["result"]["takes"] == 2


async def test_test_three_shots_on_two_models(client, ready):  # US-006-01
    ep = ready["ep"]
    job = (await client.post(f"/api/v1/episodes/{ep}/generation/test",
                             json={"models": ["kling-v3-standard", "wan-2.2"]})).json()
    assert job["status"] == "done", job
    takes = (await client.get(f"/api/v1/episodes/{ep}/takes")).json()
    assert all(t["test_run"] for t in takes)
    # Шоти з рухом (B і спокійний C — у тесті теж як рух) × 2 моделі; A — ліпсінк один раз
    b_takes = [t for t in takes if t["branch"] == "B"]
    assert len(b_takes) == 4 and {t["model"] for t in b_takes} == {"fake-kenburns"}
    assert sum(t["branch"] == "A" for t in takes) == 1
    assert {t["shot_code"] for t in takes} == {s["code"] for s in ready["shots"].values()}
    assert not any(t["status"] == "selected" for t in takes)  # тест нічого не обирає


async def test_select_reject_regenerate(client, ready):  # US-006-03
    ep, b = ready["ep"], ready["shots"]["B"]
    await client.post(f"/api/v1/episodes/{ep}/generation/run",
                      json={"shot_ids": [b["id"]], "takes": 2, "seed": 42})
    t1, t2 = [t for t in (await client.get(f"/api/v1/episodes/{ep}/takes")).json()
              if t["shot_id"] == b["id"]]
    assert (await client.post(f"/api/v1/takes/{t1['id']}/select")).json()["status"] == "selected"
    assert (await client.post(f"/api/v1/takes/{t2['id']}/select")).json()["status"] == "selected"
    statuses = {t["id"]: t["status"] for t in (await client.get(f"/api/v1/episodes/{ep}/takes")).json()}
    assert (statuses[t1["id"]], statuses[t2["id"]]) == ("done", "selected")
    assert (await client.post(f"/api/v1/takes/{t1['id']}/reject")).json()["status"] == "rejected"
    stages = (await client.get(f"/api/v1/episodes/{ep}/stages")).json()
    assert next(s for s in stages if s["stage"] == "generation")["status"] == "draft"


async def test_chaining_uses_previous_take_last_frame(client, ready):  # FR-006-03
    ep, shots = ready["ep"], ready["shots"]
    # Порядок шотів FakeLLM: C (SH01), A (SH02), B (SH03). B іде після A.
    await client.post(f"/api/v1/episodes/{ep}/generation/run",
                      json={"shot_ids": [shots["A"]["id"]]})
    a = next(t for t in (await client.get(f"/api/v1/episodes/{ep}/takes")).json()
             if t["branch"] == "A")
    await client.post(f"/api/v1/takes/{a['id']}/select")
    await client.post(f"/api/v1/episodes/{ep}/generation/run",
                      json={"shot_ids": [shots["B"]["id"]], "chain": True})
    b = next(t for t in (await client.get(f"/api/v1/episodes/{ep}/takes")).json()
             if t["branch"] == "B")
    assert b["params"]["start"] == "останній кадр S01_SH02"
    async with app.state.test_sessions() as db:
        prov = await db.get(Provenance, (await db.get(Take, b["id"])).asset_id)
        take_a = await db.get(Take, a["id"])
    assert take_a.asset_id in prov.ref_asset_ids  # кадр з дубля A
    assert len(prov.ref_asset_ids) == 2  # + еталонний портрет героя


async def test_forecast_and_budget_gate(client, ready):  # FR-006-04, FR-006-07
    ep = ready["ep"]
    f = (await client.get(f"/api/v1/episodes/{ep}/generation/forecast")).json()
    b_s = ready["shots"]["B"]["duration_s"]
    assert f["estimate_usd"] == pytest.approx(b_s * 0.10)  # Fake-відео $0.10/с, A і C — $0
    assert f["take_multiplier"] == 2.0 and f["expected_usd"] == pytest.approx(b_s * 0.10 * 2)
    assert f["shots"] == 3

    await client.put("/api/v1/budget/limits", json={"monthly_limit_usd": 100,
                                                    "episode_limit_usd": 0.05})
    job = (await client.post(f"/api/v1/episodes/{ep}/generation/run")).json()
    assert job["status"] == "needs_confirmation" and "ліміт серії" in job["result"]["reason"]
    assert (await client.get(f"/api/v1/episodes/{ep}/takes")).json() == []
    done = (await client.post(f"/api/v1/jobs/{job['id']}/confirm")).json()
    assert done["status"] == "done" and done["result"]["spent_usd"] > 0


async def test_failed_take_does_not_stop_queue(client, ready, monkeypatch):  # FR-006-06
    from app.providers import fake

    async def broken(self, *a, **k):
        raise RuntimeError("модель повернула брак")
    monkeypatch.setattr(fake.FakeVideo, "image_to_video", broken)
    ep = ready["ep"]
    job = (await client.post(f"/api/v1/episodes/{ep}/generation/run")).json()
    assert job["status"] == "done" and job["result"]["failed"] == 1 and job["result"]["done"] == 2
    failed = next(t for t in (await client.get(f"/api/v1/episodes/{ep}/takes")).json()
                  if t["status"] == "failed")
    assert "брак" in failed["error"]
    assert (await client.post(f"/api/v1/takes/{failed['id']}/select")).status_code == 409


async def test_selected_take_enters_license_check(client, ready):
    ep = ready["ep"]
    await client.post(f"/api/v1/episodes/{ep}/generation/run",
                      json={"shot_ids": [ready["shots"]["B"]["id"]]})
    b = next(t for t in (await client.get(f"/api/v1/episodes/{ep}/takes")).json()
             if t["branch"] == "B")
    await client.post(f"/api/v1/takes/{b['id']}/select")
    async with app.state.test_sessions() as db:
        asset_id = (await db.get(Take, b["id"])).asset_id
    issues = (await client.get(f"/api/v1/episodes/{ep}/license-check")).json()["issues"]
    assert asset_id in {i["asset_id"] for i in issues}


async def test_unknown_model_rejected_with_real_provider(client, ready, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("FAL_KEY", "k")
    get_settings.cache_clear()
    try:
        models = (await client.get("/api/v1/video/models")).json()
        assert {m["key"] for m in models} == {"kling-v3-standard", "kling-v3-pro", "seedance-2",
                                              "wan-2.2"}
        r = await client.post(f"/api/v1/episodes/{ready['ep']}/generation/test",
                              json={"models": ["sora-2"]})
        assert r.status_code == 422
    finally:
        get_settings.cache_clear()
    async with app.state.test_sessions() as db:
        assert (await db.scalars(select(Take))).all() == []
