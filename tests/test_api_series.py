"""Інтеграційні тести spec 001 через HTTP (T8): FR-001-01..04, AC-001-01..03."""

from app.pipeline.stages import ORDER, Stage


async def approve_until(client, ep_id: int, stage: Stage) -> None:
    for s in ORDER[: ORDER.index(stage)]:
        r = await client.post(f"/api/v1/episodes/{ep_id}/stages/{s}/approve")
        assert r.status_code == 200, r.text


async def test_series_crud(client):  # FR-001-01
    r = await client.post("/api/v1/series", json={"title": "Їжачок", "audience_age": "0-3"})
    assert r.status_code == 201
    sid = r.json()["id"]

    r = await client.patch(f"/api/v1/series/{sid}", json={"world_bible_md": "Ліс біля річки"})
    assert r.status_code == 200
    assert r.json()["world_bible_md"] == "Ліс біля річки"
    assert r.json()["audience_age"] == "0-3"  # не передане поле не змінюється

    assert [s["id"] for s in (await client.get("/api/v1/series")).json()] == [sid]
    assert (await client.delete(f"/api/v1/series/{sid}")).status_code == 204
    assert (await client.get(f"/api/v1/series/{sid}")).status_code == 404


async def test_create_series_validates_title(client):
    assert (await client.post("/api/v1/series", json={"title": ""})).status_code == 422


async def test_episodes_numbered_and_inherit_aspect(client):
    sid = (await client.post("/api/v1/series", json={"title": "S", "default_aspect": "9:16"})).json()["id"]
    e1 = (await client.post(f"/api/v1/series/{sid}/episodes", json={"title": "1"})).json()
    e2 = (await client.post(f"/api/v1/series/{sid}/episodes", json={"title": "2"})).json()
    assert (e1["number"], e2["number"]) == (1, 2)
    assert e1["aspect"] == "9:16"
    eps = (await client.get(f"/api/v1/series/{sid}/episodes")).json()
    assert [e["number"] for e in eps] == [1, 2]
    assert (await client.get(f"/api/v1/episodes/{e1['id']}")).json()["title"] == "1"


async def test_episode_for_missing_series_404(client):
    assert (await client.post("/api/v1/series/999/episodes", json={"title": "x"})).status_code == 404


async def test_new_episode_has_all_stages_not_started(client, episode):  # FR-001-02
    stages = (await client.get(f"/api/v1/episodes/{episode['id']}/stages")).json()
    assert [s["stage"] for s in stages] == [s.value for s in ORDER]
    assert {s["status"] for s in stages} == {"not_started"}
    assert stages[0]["can_start"] and not stages[1]["can_start"]


async def test_generation_blocked_without_animatic(client, episode):  # AC-001-01
    await approve_until(client, episode["id"], Stage.ANIMATIC)
    r = await client.post(f"/api/v1/episodes/{episode['id']}/stages/generation/approve")
    assert r.status_code == 409
    assert "Спершу затвердіть" in r.json()["detail"]
    assert "Аніматик" in r.json()["detail"]


async def fake_animatic(episode_id: int) -> None:
    """Готовий свіжий аніматик (без рендеру FFmpeg) — для тестів шлюзу spec 001."""
    from app.main import app
    from app.models import Asset, Render
    from app.storyboard.service import fingerprint

    async with app.state.test_sessions() as db:
        asset = Asset(kind="video", s3_key=f"test/animatic_{episode_id}.mp4", mime="video/mp4")
        db.add(asset)
        await db.flush()
        db.add(Render(episode_id=episode_id, kind="animatic", asset_id=asset.id,
                      settings={"fingerprint": await fingerprint(db, episode_id)}))
        await db.commit()


async def test_animatic_requires_render(client, episode):  # Конституція ст. 5, FR-005-04
    await approve_until(client, episode["id"], Stage.ANIMATIC)
    r = await client.post(f"/api/v1/episodes/{episode['id']}/stages/animatic/approve")
    assert r.status_code == 409 and "зберіть аніматик" in r.json()["detail"]


async def test_animatic_approval_opens_generation(client, episode):  # AC-001-02
    await approve_until(client, episode["id"], Stage.ANIMATIC)
    await fake_animatic(episode["id"])
    stages = (await client.post(f"/api/v1/episodes/{episode['id']}/stages/animatic/approve")).json()
    gen = next(s for s in stages if s["stage"] == "generation")
    assert gen["can_start"] is True


async def test_reopen_script_sends_downstream_to_review(client, episode):  # AC-001-03, FR-001-04
    await approve_until(client, episode["id"], Stage.ANIMATIC)
    r = await client.post(f"/api/v1/episodes/{episode['id']}/stages/script/reopen")
    st = {s["stage"]: s["status"] for s in r.json()}
    assert st["world"] == "approved"
    assert st["script"] == "draft"
    assert st["shotlist"] == st["storyboard"] == "review"
    assert st["animatic"] == "not_started"
    # повторний запит бачить той самий стан — він збережений у БД
    again = (await client.get(f"/api/v1/episodes/{episode['id']}/stages")).json()
    assert {s["stage"]: s["status"] for s in again} == st


async def test_unknown_stage_or_episode(client, episode):
    assert (await client.post(f"/api/v1/episodes/{episode['id']}/stages/nope/approve")).status_code == 422
    assert (await client.get("/api/v1/episodes/999/stages")).status_code == 404


async def test_delete_series_cascades(client, series, episode):
    await client.post(f"/api/v1/series/{series['id']}/characters", json={"name": "Їжачок"})
    assert (await client.delete(f"/api/v1/series/{series['id']}")).status_code == 204
    assert (await client.get(f"/api/v1/episodes/{episode['id']}")).status_code == 404
