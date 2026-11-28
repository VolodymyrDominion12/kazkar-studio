"""Spec 007 через HTTP (Fake-провайдери, справжній FFmpeg): таймлайн, звук, пост, рендер, експорт."""

import io
import json
import zipfile

import opentimelineio as otio
import pytest
from sqlalchemy import select

from app.assembly.render import default_lut
from app.main import app
from app.models import Provenance, Take
from app.pipeline.stages import Stage
from app.providers.fake import png
from app.storyboard.render import Segment, probe_video, render_animatic
from app.voice.audio import tone_wav
from test_api_generation import approve, build


async def stage_of(client, ep, stage):
    stages = (await client.get(f"/api/v1/episodes/{ep}/stages")).json()
    return next(s for s in stages if s["stage"] == stage)


async def select_all(client, ep):
    await client.post(f"/api/v1/episodes/{ep}/generation/run")
    for t in (await client.get(f"/api/v1/episodes/{ep}/takes")).json():
        if t["status"] == "done":
            await client.post(f"/api/v1/takes/{t['id']}/select")


@pytest.fixture
async def ready(client, series):
    data = await build(client, series)
    await select_all(client, data["ep"])
    await approve(client, data["ep"], Stage.GENERATION)
    return data


async def timeline(client, ep):
    return (await client.get(f"/api/v1/episodes/{ep}/timeline")).json()


async def test_generation_gate_requires_selected_take_for_every_shot(client, series):  # ст. 5
    data = await build(client, series)
    ep = data["ep"]
    r = await client.post(f"/api/v1/episodes/{ep}/stages/generation/approve")
    assert r.status_code == 409 and "Немає обраного дубля" in r.json()["detail"]
    r = await client.post(f"/api/v1/episodes/{ep}/final/render")
    assert r.status_code == 409 and "Генерація руху" in r.json()["detail"]
    await select_all(client, ep)
    await approve(client, ep, Stage.GENERATION)
    assert (await stage_of(client, ep, "assembly"))["can_start"] is True


async def test_timeline_from_selected_takes(client, ready):  # US-007-01, FR-007-01
    ep, shots = ready["ep"], ready["shots"]
    tl = await timeline(client, ep)
    order = sorted(shots.values(), key=lambda s: s["order"])
    assert [c["shot_id"] for c in tl["clips"]] == [s["id"] for s in order]
    assert all(c["kind"] == "take" for c in tl["clips"]) and tl["warnings"] == []
    assert tl["duration_s"] == pytest.approx(sum(s["duration_s"] for s in order), abs=0.1)
    assert any(a["role"] == "voice" for a in tl["audio"]) and tl["subtitles"] >= 1

    r = await client.get(f"/api/v1/episodes/{ep}/timeline.otio")
    t = otio.adapters.read_from_string(r.text, "otio_json")
    assert t.tracks[0].duration().to_seconds() == pytest.approx(tl["duration_s"])
    assert "Ой, вже ранок!" in (await client.get(f"/api/v1/episodes/{ep}/subtitles.srt")).text


async def test_trim_and_swap(client, ready):  # US-007-01
    ep, b = ready["ep"], ready["shots"]["B"]
    r = await client.patch(f"/api/v1/episodes/{ep}/timeline/clips/{b['id']}",
                           json={"in_s": 0.4, "out_s": 2.0})
    clip = next(c for c in r.json()["clips"] if c["shot_id"] == b["id"])
    assert (clip["in_s"], clip["out_s"], clip["duration_s"]) == (0.4, 2.0, 1.6)
    assert (await stage_of(client, ep, "assembly"))["status"] == "draft"

    before = [c["shot_id"] for c in r.json()["clips"]]
    r = await client.post(f"/api/v1/episodes/{ep}/timeline/clips/{b['id']}/move",
                          json={"direction": "up"})
    after = [c["shot_id"] for c in r.json()["clips"]]
    i = before.index(b["id"])
    assert i > 0 and after[i - 1] == b["id"] and after[i] == before[i - 1]
    assert r.json()["clips"][i - 1]["start_s"] < r.json()["clips"][i]["start_s"]

    bad = await client.patch(f"/api/v1/episodes/{ep}/timeline/clips/{b['id']}",
                             json={"in_s": 2, "out_s": 1})
    assert bad.status_code == 422
    reset = (await client.post(f"/api/v1/episodes/{ep}/timeline/reset")).json()
    assert [c["shot_id"] for c in reset["clips"]] == before  # порядок шотів і повна довжина
    assert next(c for c in reset["clips"] if c["shot_id"] == b["id"])["in_s"] == 0.0


async def test_music_generate_upload_and_select(client, ready):  # US-007-02
    ep = ready["ep"]
    job = (await client.post(f"/api/v1/episodes/{ep}/music/generate",
                             json={"prompt": "тепла колискова, піано і дзвіночки"})).json()
    assert job["status"] == "done", job
    tl = await timeline(client, ep)
    assert tl["music"]["asset_id"] == job["result"]["asset_id"]
    assert tl["music"]["duration_s"] == pytest.approx(tl["body_end_s"] - tl["body_start_s"],
                                                      abs=0.1)
    music = next(a for a in tl["audio"] if a["role"] == "music")
    assert music["duration_s"] == pytest.approx(tl["duration_s"]) and music["volume"] == 0.25

    up = await client.post(f"/api/v1/episodes/{ep}/timeline/music/upload",
                           files={"file": ("my.wav", tone_wav(2.0), "audio/wav")})
    assert up.status_code == 201 and up.json()["music"]["duration_s"] == pytest.approx(2.0)
    r = await client.put(f"/api/v1/episodes/{ep}/timeline/music",
                         json={"asset_id": job["result"]["asset_id"], "volume": 0.4})
    assert r.json()["music"]["volume"] == 0.4
    assert (await client.delete(f"/api/v1/episodes/{ep}/timeline/music")).json()["music"] is None
    assert (await client.put(f"/api/v1/episodes/{ep}/timeline/music",
                             json={"asset_id": 99999})).status_code == 404


async def test_sfx_generate_and_upload(client, ready, monkeypatch):  # US-007-02, ст. 6
    from app.providers import fake

    ep, b, a = ready["ep"], ready["shots"]["B"], ready["shots"]["A"]
    job = (await client.post(f"/api/v1/episodes/{ep}/timeline/sfx/{b['id']}/generate",
                             json={"prompt": "кроки по листю"})).json()
    assert job["status"] == "done", job
    tl = await timeline(client, ep)
    clip = next(c for c in tl["clips"] if c["shot_id"] == b["id"])
    assert clip["sfx"]["align"] == "take"
    async with app.state.test_sessions() as db:
        prov = await db.get(Provenance, clip["sfx"]["asset_id"])
        take = await db.get(Take, clip["take_id"])
    assert prov.ref_asset_ids == [take.asset_id] and prov.prompt == "кроки по листю"

    up = await client.post(f"/api/v1/episodes/{ep}/timeline/sfx/{a['id']}/upload",
                           files={"file": ("birds.wav", tone_wav(1.0), "audio/wav")})
    assert up.status_code == 201
    sfx = [x for x in up.json()["audio"] if x["role"] == "sfx"]
    assert len(sfx) == 2
    r = await client.patch(f"/api/v1/episodes/{ep}/timeline/sfx/{a['id']}", json={"volume": 0.9})
    assert next(c for c in r.json()["clips"] if c["shot_id"] == a["id"])["sfx"]["volume"] == 0.9
    r = await client.delete(f"/api/v1/episodes/{ep}/timeline/sfx/{a['id']}")
    assert len([x for x in r.json()["audio"] if x["role"] == "sfx"]) == 1

    # MMAudio: ваги CC BY-NC → фолі потрапляє в ліцензійну перевірку як помилка
    orig = fake.FakeSfx.foley

    async def noncommercial(self, *args, **kw):
        res = await orig(self, *args, **kw)
        res.provider, res.license, res.commercial_ok = "fal", "cc-by-nc-4.0", False
        return res
    monkeypatch.setattr(fake.FakeSfx, "foley", noncommercial)
    job = (await client.post(f"/api/v1/episodes/{ep}/timeline/sfx/{b['id']}/generate")).json()
    await client.post(f"/api/v1/episodes/{ep}/final/render")
    issues = (await client.get(f"/api/v1/episodes/{ep}/license-check")).json()["issues"]
    assert any(i["asset_id"] == job["result"]["asset_id"] and "cc-by-nc-4.0" in i["reason"]
               for i in issues)


async def test_postprocess_chain(client, ready):  # FR-007-02
    ep = ready["ep"]
    r = await client.post(f"/api/v1/episodes/{ep}/post",
                          json={"upscale": "fal", "deflicker": False})
    assert r.status_code == 422 and "FAL_KEY" in r.json()["detail"]
    job = (await client.post(f"/api/v1/episodes/{ep}/post",
                             json={"upscale": "ffmpeg", "interpolate": "ffmpeg"})).json()
    assert job["status"] == "done", job
    res = job["result"]
    assert res["steps"] == ["upscale", "interpolate", "deflicker"]
    assert res["takes"] == 2 and res["done"] == 2  # A і B; C — сегмент аніматика
    async with app.state.test_sessions() as db:
        takes = (await db.scalars(select(Take).where(Take.post_asset_id.is_not(None)))).all()
        assert len(takes) == 2
        chain, aid = [], takes[0].post_asset_id
        while aid != takes[0].asset_id:  # deflicker → interpolate → upscale → дубль
            p = await db.get(Provenance, aid)
            chain.append(p.model)
            aid = p.ref_asset_ids[0]
    assert chain == ["deflicker", "framerate-blend", "lanczos-1080p"]
    tl = await timeline(client, ep)
    assert {c["asset_id"] for c in tl["clips"]} >= {t.post_asset_id for t in takes}
    assert any("(пост)" in c["name"] for c in tl["clips"])


async def test_final_render_and_freshness(client, ready):  # US-007-03, FR-007-03
    ep, b = ready["ep"], ready["shots"]["B"]
    r = await client.post(f"/api/v1/episodes/{ep}/stages/assembly/approve")
    assert r.status_code == 409 and "фінальний рендер" in r.json()["detail"]
    job = (await client.post(f"/api/v1/episodes/{ep}/final/render")).json()
    assert job["status"] == "done", job
    assert job["result"]["size"] == "1920x1080"
    status = (await client.get(f"/api/v1/episodes/{ep}/final/status")).json()
    assert status["can_approve"] and status["render"]["kind"] == "final"
    video = await client.get(f"/api/v1/renders/{status['render']['id']}/file")
    info = probe_video(video.content)
    assert (info["width"], info["height"]) == (1920, 1080) and info["has_audio"]
    await approve(client, ep, Stage.ASSEMBLY)

    await client.patch(f"/api/v1/episodes/{ep}/timeline/clips/{b['id']}",
                       json={"in_s": 0, "out_s": 1.0})
    status = (await client.get(f"/api/v1/episodes/{ep}/final/status")).json()
    assert not status["can_approve"] and "застарів" in status["problem"]
    assert (await stage_of(client, ep, "assembly"))["status"] == "draft"


async def test_series_templates(client, series, ready):  # FR-007-05
    sid, ep = series["id"], ready["ep"]
    intro = render_animatic([Segment(1.0, "pan", png(64, 36, 8))], [], None, "16:9",
                            False).video
    r = await client.post(f"/api/v1/series/{sid}/templates/intro",
                          files={"file": ("intro.mp4", intro, "video/mp4")})
    assert r.status_code == 201 and r.json()["duration_s"] == pytest.approx(1.0, abs=0.05)
    r = await client.post(f"/api/v1/series/{sid}/templates/endcard",
                          files={"file": ("end.png", png(32, 18, 1), "image/png")},
                          data={"duration_s": "2"})
    assert r.json()["duration_s"] == 2.0
    r = await client.post(f"/api/v1/series/{sid}/templates/lut",
                          files={"file": ("bad.cube", b"nope", "text/plain")})
    assert r.status_code == 422 and "LUT_3D_SIZE" in r.json()["detail"]
    r = await client.post(f"/api/v1/series/{sid}/templates/lut",
                          files={"file": ("warm.cube", default_lut(5).encode(), "text/plain")})
    assert r.status_code == 201
    assert (await client.post(f"/api/v1/series/{sid}/templates/intro",
                              files={"file": ("x.txt", b"x", "text/plain")})).status_code == 415
    kinds = {t["kind"] for t in (await client.get(f"/api/v1/series/{sid}/templates")).json()}
    assert kinds == {"intro", "endcard", "lut"}

    tl = await timeline(client, ep)
    assert tl["clips"][0]["kind"] == "intro" and tl["clips"][-1]["kind"] == "endcard"
    assert tl["body_start_s"] == pytest.approx(1.0)
    job = (await client.post(f"/api/v1/episodes/{ep}/final/render")).json()
    assert job["status"] == "done", job
    assert job["result"]["duration_s"] == pytest.approx(tl["duration_s"])
    await client.delete(f"/api/v1/series/{sid}/templates/endcard")
    assert (await timeline(client, ep))["clips"][-1]["kind"] == "take"


async def test_export_package_for_resolve(client, ready):  # US-007-04, FR-007-04
    ep = ready["ep"]
    await client.post(f"/api/v1/episodes/{ep}/music/generate", json={"prompt": "весела пісня"})
    job = (await client.post(f"/api/v1/episodes/{ep}/export")).json()
    assert job["status"] == "done", job
    status = (await client.get(f"/api/v1/episodes/{ep}/final/status")).json()
    r = await client.get(f"/api/v1/exports/{status['export']['id']}/file")
    assert r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(z.namelist())
    assert {"timeline.otio", "timeline.fcpxml", "subtitles.srt", "README.txt",
            "media/grade.cube"} <= names
    t = otio.adapters.read_from_string(z.read("timeline.otio").decode(), "otio_json")
    urls = {c.media_reference.target_url for c in t.find_clips()}
    assert urls and urls <= names  # кожне посилання веде на файл у пакеті
    assert all(n.isascii() for n in names)  # шляхи без кирилиці (Resolve на Windows)
    assert any(tr.name.endswith("Музика") for tr in t.tracks)
    assert b"<fcpxml" in z.read("timeline.fcpxml")
    assert json.loads(z.read("timeline.otio"))["OTIO_SCHEMA"] == "Timeline.1"


async def test_budget_forecast_for_paid_post(client, ready, monkeypatch):
    from app.budget import estimate_job
    from app.config import get_settings

    ep = ready["ep"]
    monkeypatch.setenv("FAL_KEY", "k")
    get_settings.cache_clear()
    try:
        async with app.state.test_sessions() as db:
            cost = await estimate_job(db, "assembly.post", ep,
                                      {"upscale": "fal", "interpolate": "fal"})
            music = await estimate_job(db, "assembly.music", ep, {"duration_s": 100})
    finally:
        get_settings.cache_clear()
    durations = [s["duration_s"] for k, s in ready["shots"].items() if k != "C"]
    assert cost > 0 and cost == pytest.approx(sum(d * 0.06 for d in durations), rel=0.5)
    assert music == pytest.approx(0.05)
