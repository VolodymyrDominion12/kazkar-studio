"""Spec 002 через HTTP: сценарій, версії, diff, задачі, таблиця шотів (FakeLLM)."""

import pytest

from app.pipeline.stages import Stage


async def approve(client, ep_id: int, *stages: Stage) -> None:
    for s in stages:
        r = await client.post(f"/api/v1/episodes/{ep_id}/stages/{s}/approve")
        assert r.status_code == 200, r.text


async def stage_status(client, ep_id: int, stage: Stage) -> str:
    stages = (await client.get(f"/api/v1/episodes/{ep_id}/stages")).json()
    return next(s["status"] for s in stages if s["stage"] == stage)


@pytest.fixture
async def ready_episode(client, series, episode) -> dict:
    """Серія з героєм і локацією, світ затверджено."""
    sid = series["id"]
    await client.post(f"/api/v1/series/{sid}/characters", json={"name": "Їжачок"})
    await client.post(f"/api/v1/series/{sid}/locations", json={"name": "Нора під дубом"})
    await approve(client, episode["id"], Stage.WORLD)
    return episode


async def make_shots(client, ep_id: int) -> dict:
    await client.post(f"/api/v1/episodes/{ep_id}/script/versions", json={"text_md": "Сцена 1"})
    await approve(client, ep_id, Stage.SCRIPT)
    job = (await client.post(f"/api/v1/episodes/{ep_id}/shots/generate")).json()
    assert job["status"] == "done", job
    return (await client.get(f"/api/v1/episodes/{ep_id}/shots")).json()


# --- Сценарій -------------------------------------------------------------------

async def test_generate_script_requires_world_approved(client, episode):  # FR-001-05
    r = await client.post(f"/api/v1/episodes/{episode['id']}/script/generate",
                          json={"idea": "Їжачок шукає осінній листок"})
    assert r.status_code == 409 and "Світ і стиль" in r.json()["detail"]


async def test_generate_script_creates_llm_version_and_cost(client, ready_episode):  # US-002-01
    ep = ready_episode["id"]
    r = await client.post(f"/api/v1/episodes/{ep}/script/generate",
                          json={"idea": "Їжачок шукає осінній листок"})
    assert r.status_code == 202
    job = r.json()
    assert job["kind"] == "script.generate" and job["status"] == "done", job
    vid = job["result"]["script_version_id"]

    v = (await client.get(f"/api/v1/script-versions/{vid}")).json()
    assert v["source"] == "llm" and "Їжачок шукає осінній листок" in v["text_md"]
    assert v["idea"] == "Їжачок шукає осінній листок"
    assert await stage_status(client, ep, Stage.SCRIPT) == "draft"

    assert (await client.get(f"/api/v1/jobs/{job['id']}")).json()["status"] == "done"


async def test_cost_entry_recorded_for_llm_job(client, ready_episode):  # Конституція ст. 4
    from sqlalchemy import select

    from app.main import app
    from app.models import CostEntry

    ep = ready_episode["id"]
    job = (await client.post(f"/api/v1/episodes/{ep}/script/generate",
                             json={"idea": "Ідея серії"})).json()
    async with app.state.test_sessions() as db:
        rows = (await db.scalars(select(CostEntry))).all()
    assert [(r.provider, r.job_id, r.episode_id) for r in rows] == [("fake-llm", job["id"], ep)]


async def test_versions_and_diff(client, episode):  # FR-002-03, US-002-02
    ep = episode["id"]
    url = f"/api/v1/episodes/{ep}/script/versions"
    a = (await client.post(url, json={"text_md": "Рядок 1\nРядок 2"})).json()
    b = (await client.post(url, json={"text_md": "Рядок 1\nРядок 2 змінено"})).json()
    assert a["source"] == "human"
    assert [v["id"] for v in (await client.get(url)).json()] == [b["id"], a["id"]]

    d = (await client.get(f"/api/v1/episodes/{ep}/script/diff",
                          params={"a": a["id"], "b": b["id"]})).json()
    assert "-Рядок 2" in d["diff"] and "+Рядок 2 змінено" in d["diff"]
    assert (await client.get(f"/api/v1/episodes/{ep}/script/diff",
                             params={"a": a["id"], "b": 999})).status_code == 404


async def test_new_version_reopens_approved_script(client, ready_episode):  # FR-001-04
    ep = ready_episode["id"]
    url = f"/api/v1/episodes/{ep}/script/versions"
    await client.post(url, json={"text_md": "v1"})
    await approve(client, ep, Stage.SCRIPT)
    await client.post(url, json={"text_md": "v2"})
    assert await stage_status(client, ep, Stage.SCRIPT) == "draft"


async def test_age_check_warns_but_does_not_block(client, episode):  # FR-002-06
    ep = episode["id"]
    url = f"/api/v1/episodes/{ep}/script/versions"
    ok = (await client.post(url, json={"text_md": "Їжачок їсть яблуко"})).json()
    bad = (await client.post(url, json={"text_md": "Вовк погрожує зброєю"})).json()

    j1 = (await client.post(f"/api/v1/script-versions/{ok['id']}/age-check")).json()
    assert j1["result"]["ok"] is True and j1["result"]["warnings"] == []
    j2 = (await client.post(f"/api/v1/script-versions/{bad['id']}/age-check")).json()
    assert j2["result"]["ok"] is False and j2["result"]["warnings"]
    v = (await client.get(f"/api/v1/script-versions/{bad['id']}")).json()
    assert v["age_check"]["ok"] is False
    # Попередження не блокує затвердження
    await approve(client, ep, Stage.WORLD, Stage.SCRIPT)


# --- Таблиця шотів --------------------------------------------------------------------

async def test_shotlist_requires_approved_script(client, ready_episode):  # FR-001-05
    ep = ready_episode["id"]
    await client.post(f"/api/v1/episodes/{ep}/script/versions", json={"text_md": "Сцена"})
    r = await client.post(f"/api/v1/episodes/{ep}/shots/generate")
    assert r.status_code == 409 and "Сценарій" in r.json()["detail"]


async def test_generate_shotlist(client, ready_episode):  # US-002-03, AC-002-01, AC-002-02
    ep = ready_episode["id"]
    table = await make_shots(client, ep)
    shots = table["shots"]
    assert [s["code"] for s in shots] == ["S01_SH01", "S01_SH02", "S01_SH03"]
    assert [s["branch"] for s in shots] == ["C", "A", "B"]  # FR-002-05
    assert abs(sum(s["duration_s"] for s in shots) - 60) <= 6  # 60 ± 10%
    assert shots[1]["dialogue"] == "Ой, вже ранок!"
    assert len(shots[1]["character_ids"]) == 1  # «Їжачок» зіставлено з біблією
    assert table["scenes"][0]["location_id"] is not None  # «Нора під дубом»
    assert await stage_status(client, ep, Stage.SHOTLIST) == "draft"

    est = table["estimate"]  # US-002-04
    assert est["total_duration_s"] == sum(s["duration_s"] for s in shots)
    paid = sum(s["duration_s"] for s in shots if s["branch"] != "C")
    assert est["estimated_cost_usd"] == pytest.approx(paid * 0.10 * 2.0)


async def test_regenerating_replaces_table(client, ready_episode):
    ep = ready_episode["id"]
    await make_shots(client, ep)
    await client.post(f"/api/v1/episodes/{ep}/shots/generate")
    table = (await client.get(f"/api/v1/episodes/{ep}/shots")).json()
    assert len(table["shots"]) == 3 and len(table["scenes"]) == 1


async def test_codes_survive_reorder_and_deletion(client, ready_episode):  # FR-002-04
    ep = ready_episode["id"]
    shots = (await make_shots(client, ep))["shots"]
    ids = [s["id"] for s in shots]

    r = await client.post(f"/api/v1/episodes/{ep}/shots/reorder",
                          json={"shot_ids": list(reversed(ids))})
    assert [s["code"] for s in r.json()] == ["S01_SH03", "S01_SH02", "S01_SH01"]

    # Видаляємо останній за кодом і додаємо новий — код SH03 не перевикористовується
    assert (await client.delete(f"/api/v1/shots/{ids[2]}")).status_code == 204
    scene_id = shots[0]["scene_id"]
    new = (await client.post(f"/api/v1/scenes/{scene_id}/shots",
                             json={"action": "Їжачок махає лапкою", "duration_s": 3})).json()
    assert new["code"] == "S01_SH04"
    assert new["branch"] == "C"


async def test_reorder_rejects_incomplete_list(client, ready_episode):
    ep = ready_episode["id"]
    shots = (await make_shots(client, ep))["shots"]
    r = await client.post(f"/api/v1/episodes/{ep}/shots/reorder",
                          json={"shot_ids": [shots[0]["id"]]})
    assert r.status_code == 422


async def test_patch_shot(client, ready_episode, series):
    ep = ready_episode["id"]
    shots = (await make_shots(client, ep))["shots"]
    sid = shots[0]["id"]
    r = await client.patch(f"/api/v1/shots/{sid}",
                           json={"duration_s": 7.5, "branch": "B", "character_ids": [],
                                 "code": "HACK"})
    body = r.json()
    assert r.status_code == 200
    assert body["duration_s"] == 7.5 and body["branch"] == "B" and body["character_ids"] == []
    assert body["code"] == "S01_SH01"  # код не змінюється (FR-002-04)

    assert (await client.patch(f"/api/v1/shots/{sid}", json={"branch": "D"})).status_code == 422
    other = (await client.post("/api/v1/series", json={"title": "Інший"})).json()
    foreign = (await client.post(f"/api/v1/series/{other['id']}/characters",
                                 json={"name": "Чужий"})).json()
    r = await client.patch(f"/api/v1/shots/{sid}", json={"character_ids": [foreign["id"]]})
    assert r.status_code == 422


async def test_editing_shots_reopens_approved_shotlist(client, ready_episode):
    ep = ready_episode["id"]
    shots = (await make_shots(client, ep))["shots"]
    await approve(client, ep, Stage.SHOTLIST)
    await client.patch(f"/api/v1/shots/{shots[0]['id']}", json={"action": "Інша дія"})
    assert await stage_status(client, ep, Stage.SHOTLIST) == "draft"


async def test_failed_job_reports_error(client, ready_episode):
    ep = ready_episode["id"]
    await approve(client, ep, Stage.SCRIPT)  # сценарій затверджено, але версій немає
    job = (await client.post(f"/api/v1/episodes/{ep}/shots/generate")).json()
    assert job["status"] == "failed" and "Немає сценарію" in job["error"]


async def test_delete_series_with_costs(client, ready_episode, series):  # FK SET NULL
    ep = ready_episode["id"]
    await client.post(f"/api/v1/episodes/{ep}/script/generate", json={"idea": "Ідея серії"})
    assert (await client.delete(f"/api/v1/series/{series['id']}")).status_code == 204


async def test_job_deleted_while_running_is_ignored(client, ready_episode, series, monkeypatch):
    """Серію видалили посеред задачі: воркер не падає, а тихо завершується."""
    from app import jobs
    from app.main import app

    async def deleting_handler(db, job):
        await client.delete(f"/api/v1/series/{series['id']}")
        raise RuntimeError("дані зникли")
    monkeypatch.setitem(jobs.HANDLERS, "test.delete", deleting_handler)
    async with app.state.test_sessions() as db:
        job = await jobs.create_job(db, "test.delete", ready_episode["id"], {})
    await jobs.execute(job.id, app.state.test_sessions)  # не кидає виняток
    assert (await client.get(f"/api/v1/jobs/{job.id}")).status_code == 404
