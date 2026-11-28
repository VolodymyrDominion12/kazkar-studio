"""Spec 008 через HTTP (Fake-провайдери, справжній FFmpeg): пропозиції, кроп, рендер, шлюзи."""

import pytest
from sqlalchemy import select

from app import licensing
from app.config import get_settings
from app.main import app
from app.models import Provenance
from app.pipeline.stages import Stage
from app.storyboard.render import probe_video
from test_api_assembly import select_all, stage_of
from test_api_generation import approve, build


@pytest.fixture
def limits(monkeypatch):
    """Тестова серія триває ~9 с — зменшуємо межі пропозицій."""
    def set_(min_s=2, max_s=60):
        monkeypatch.setenv("SHORTS_MIN_S", str(min_s))
        monkeypatch.setenv("SHORTS_MAX_S", str(max_s))
        get_settings.cache_clear()
    set_()
    yield set_
    get_settings.cache_clear()


async def assembled(client, series) -> dict:
    data = await build(client, series)
    ep = data["ep"]
    await select_all(client, ep)
    await approve(client, ep, Stage.GENERATION)
    job = (await client.post(f"/api/v1/episodes/{ep}/final/render")).json()
    assert job["status"] == "done", job
    return data


@pytest.fixture
async def ready(client, series, limits):
    data = await assembled(client, series)
    await approve(client, data["ep"], Stage.ASSEMBLY)
    return data


async def shorts(client, ep):
    return (await client.get(f"/api/v1/episodes/{ep}/shorts")).json()


async def test_gate_requires_approved_assembly(client, series, limits):  # ст. 5
    data = await assembled(client, series)
    r = await client.post(f"/api/v1/episodes/{data['ep']}/shorts/suggest")
    assert r.status_code == 409 and "Монтаж" in r.json()["detail"]
    r = await client.post(f"/api/v1/episodes/{data['ep']}/stages/shorts/approve")
    assert r.status_code == 409


async def test_suggest_favorites_and_limits(client, ready, limits):  # US-008-01, FR-008-04
    ep, shots = ready["ep"], ready["shots"]
    limits(min_s=15)
    r = await client.post(f"/api/v1/episodes/{ep}/shorts/suggest")
    assert r.status_code == 409 and "закоротка" in r.json()["detail"]

    limits(min_s=2, max_s=5)
    fav = shots["C"]["id"]
    assert (await client.put(f"/api/v1/shots/{fav}/favorite", json={"favorite": True})
            ).json()["favorite"] is True
    assert (await stage_of(client, ep, "assembly"))["status"] == "approved"  # не «торкається»
    out = (await client.post(f"/api/v1/episodes/{ep}/shorts/suggest")).json()
    assert 1 <= len(out["shorts"]) <= 5 and out["max_s"] == 5
    for s in out["shorts"]:
        assert 2 <= s["duration_s"] <= 5 and s["source"] == "suggested"
        assert s["related_episode_id"] == ep and s["status"] == "not_rendered"
        assert s["endcard_text"].startswith("Повна серія")
    assert "⭐ 1" in out["shorts"][0]["reason"]
    again = (await client.post(f"/api/v1/episodes/{ep}/shorts/suggest")).json()
    assert len(again["shorts"]) == len(out["shorts"])  # старі пропозиції замінено

    bad = await client.post(f"/api/v1/episodes/{ep}/shorts", json={"start_s": 0, "end_s": 6})
    assert bad.status_code == 422 and "не довше 5" in bad.json()["detail"]
    bad = await client.post(f"/api/v1/episodes/{ep}/shorts", json={"start_s": 1, "end_s": 99})
    assert bad.status_code == 422 and "за межі" in bad.json()["detail"]


async def test_crop_render_freshness_and_approval(client, ready):  # US-008-02, FR-008-01..03
    ep = ready["ep"]
    s = (await client.post(f"/api/v1/episodes/{ep}/shorts",
                           json={"title": "Ранок", "start_s": 0.5, "end_s": 4.5})).json()
    r = await client.patch(f"/api/v1/shorts/{s['id']}", json={
        "crop": [{"t": 3, "x": 0.8}, {"t": 0, "x": 0.2}, {"t": 99, "x": 0.5}]})
    assert r.json()["crop"] == [{"t": 0.0, "x": 0.2}, {"t": 3.0, "x": 0.8},
                                {"t": 4.0, "x": 0.5}]
    jpg = await client.get(f"/api/v1/shorts/{s['id']}/preview.jpg", params={"t": 1})
    assert jpg.status_code == 200 and jpg.content[:2] == b"\xff\xd8"

    job = (await client.post(f"/api/v1/shorts/{s['id']}/render")).json()
    assert job["status"] == "done", job
    assert job["result"]["cropped"] is True and job["result"]["subtitles"] >= 1
    s = next(x for x in (await shorts(client, ep))["shorts"] if x["id"] == s["id"])
    assert s["status"] == "fresh" and s["rendered"]["duration_s"] == 4.0
    video = (await client.get(f"/api/v1/shorts/{s['id']}/file")).content
    info = probe_video(video)
    assert (info["width"], info["height"]) == (1080, 1920) and info["has_audio"]
    async with app.state.test_sessions() as db:  # ст. 4: Short походить від фіналу
        prov = await db.scalar(select(Provenance).where(Provenance.asset_id == s["asset_id"]))
        assert prov.provider == "ffmpeg" and prov.ref_asset_ids == [
            (await shorts(client, ep))["final_asset_id"]]
    await approve(client, ep, Stage.SHORTS)

    # FR-008-03: посилання на ролик повної серії не робить Short застарілим
    r = await client.patch(f"/api/v1/shorts/{s['id']}",
                           json={"related_video": "https://youtu.be/abc123"})
    assert r.json()["related_video"] == "https://youtu.be/abc123" and r.json()["status"] == "fresh"
    assert (await stage_of(client, ep, "shorts"))["status"] == "approved"

    r = await client.patch(f"/api/v1/shorts/{s['id']}", json={"endcard_text": "Дивіться далі"})
    assert r.json()["status"] == "stale"
    assert (await stage_of(client, ep, "shorts"))["status"] == "draft"
    r = await client.post(f"/api/v1/episodes/{ep}/stages/shorts/approve")
    assert r.status_code == 409 and "застарів" in r.json()["detail"]

    async with app.state.test_sessions() as db:  # ст. 6: Short — корінь ліцензійної перевірки
        assert s["asset_id"] in await licensing.roots(db, ep)


async def test_shorts_only_series(client, limits):  # US-008-03, FR-008-04
    series = (await client.post("/api/v1/series", json={"title": "Хвилинка", "format": "shorts",
                                                       "subtitle_style": {"color": "#FFEE00"}})
              ).json()
    assert series["default_aspect"] == "9:16" and series["format"] == "shorts"
    assert series["subtitle_style"] == {"color": "#FFEE00"}
    bad = await client.post("/api/v1/series", json={"title": "x", "subtitle_style": {"size": 2}})
    assert bad.status_code == 422
    sid = series["id"]
    r = await client.post(f"/api/v1/series/{sid}/episodes", json={"title": "Д", "aspect": "16:9"})
    assert r.status_code == 422
    r = await client.post(f"/api/v1/series/{sid}/episodes",
                          json={"title": "Д", "target_duration_s": 90})
    assert r.status_code == 422 and "60" in r.json()["detail"]

    data = await assembled(client, series)
    ep = data["ep"]
    limits(max_s=3)  # фінал ~9 с довший за ліміт → монтаж не затверджується
    r = await client.post(f"/api/v1/episodes/{ep}/stages/assembly/approve")
    assert r.status_code == 409 and "тільки Shorts" in r.json()["detail"]
    limits()
    await approve(client, ep, Stage.ASSEMBLY)
    out = (await client.post(f"/api/v1/episodes/{ep}/shorts/suggest")).json()
    [whole] = out["shorts"]
    assert whole["source"] == "whole" and whole["endcard_text"] == ""
    assert whole["duration_s"] == pytest.approx(out["final_duration_s"])
    assert out["final_aspect"] == "9:16"
    job = (await client.post(f"/api/v1/shorts/{whole['id']}/render")).json()
    assert job["status"] == "done", job
    assert job["result"]["cropped"] is False
    await approve(client, ep, Stage.SHORTS)
