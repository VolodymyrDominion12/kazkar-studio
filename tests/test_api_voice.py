"""Spec 003 через HTTP: каст, репліки, синтез (FakeTTS), власні записи, дублі, SRT."""

import pytest
from sqlalchemy import select

from app.main import app
from app.models import CostEntry, Provenance
from app.pipeline.stages import Stage
from app.voice.audio import tone_wav


async def approve(client, ep_id, *stages):
    for s in stages:
        r = await client.post(f"/api/v1/episodes/{ep_id}/stages/{s}/approve")
        assert r.status_code == 200, r.text


async def stage_status(client, ep_id, stage):
    stages = (await client.get(f"/api/v1/episodes/{ep_id}/stages")).json()
    return next(s["status"] for s in stages if s["stage"] == stage)


async def rows(model):
    async with app.state.test_sessions() as db:
        return (await db.scalars(select(model))).all()


@pytest.fixture
async def voiced(client, series, episode):
    """Серія з таблицею шотів (FakeLLM), затвердженою до озвучки, і підтягнутими репліками."""
    ep = episode["id"]
    hedge = (await client.post(f"/api/v1/series/{series['id']}/characters",
                               json={"name": "Їжачок"})).json()
    await client.post(f"/api/v1/episodes/{ep}/script/versions", json={"text_md": "Сцена"})
    await approve(client, ep, Stage.WORLD, Stage.SCRIPT)
    await client.post(f"/api/v1/episodes/{ep}/shots/generate")
    await approve(client, ep, Stage.SHOTLIST)
    r = await client.post(f"/api/v1/episodes/{ep}/lines/sync")
    assert r.json() == {"created": 1}
    lines = (await client.get(f"/api/v1/episodes/{ep}/lines")).json()
    return {"ep": ep, "hedge": hedge, "line": lines[0], "series": series}


async def test_sync_lines_from_shots(client, voiced):
    line = voiced["line"]
    assert line["text"] == "Ой, вже ранок!" and line["shot_code"] == "S01_SH02"
    assert line["character_id"] == voiced["hedge"]["id"]
    # повторний виклик не дублює
    assert (await client.post(f"/api/v1/episodes/{voiced['ep']}/lines/sync")).json() == {"created": 0}


async def test_synthesis_requires_approved_shotlist(client, episode):
    r = await client.post(f"/api/v1/episodes/{episode['id']}/voice/synthesize")
    assert r.status_code == 409


async def test_synthesize_episode_measures_and_logs(client, voiced):  # US-003-02, FR-003-02
    ep = voiced["ep"]
    job = (await client.post(f"/api/v1/episodes/{ep}/voice/synthesize")).json()
    assert job["status"] == "done", job
    assert job["result"]["synthesized"] == 1

    [line] = (await client.get(f"/api/v1/episodes/{ep}/lines")).json()
    [clip] = line["clips"]
    assert clip["take"] == 1 and clip["selected"] and clip["provider"] == "fake"
    assert line["duration_s"] == pytest.approx(1.0, abs=0.05)  # 14 символів / 14 с⁻¹, ffprobe

    shots = (await client.get(f"/api/v1/episodes/{ep}/shots")).json()["shots"]
    assert next(s for s in shots if s["code"] == "S01_SH02")["duration_s"] == 2.0  # мін. шоту
    assert await stage_status(client, ep, Stage.VOICE) == "draft"

    audio = await client.get(f"/api/v1/audio-clips/{clip['id']}/file")
    assert audio.status_code == 200 and audio.content[:4] == b"RIFF"

    # Конституція ст. 4: Provenance + CostEntry
    [prov] = await rows(Provenance)
    assert prov.provider == "fake" and prov.prompt == "Ой, вже ранок!" and prov.shot_id
    assert any(c.provider == "fake" and c.job_id == job["id"] for c in await rows(CostEntry))


async def test_regenerate_line_adds_take_and_select(client, voiced):
    lid = voiced["line"]["id"]
    await client.post(f"/api/v1/lines/{lid}/synthesize")
    await client.post(f"/api/v1/lines/{lid}/synthesize")
    [line] = (await client.get(f"/api/v1/episodes/{voiced['ep']}/lines")).json()
    assert [(c["take"], c["selected"]) for c in line["clips"]] == [(1, False), (2, True)]

    [line] = (await client.post(f"/api/v1/audio-clips/{line['clips'][0]['id']}/select")).json()
    assert [c["selected"] for c in line["clips"]] == [True, False]


async def test_cast_upload_skips_synthesis_and_strict_provider(client, voiced):  # US-003-01
    hid, ep = voiced["hedge"]["id"], voiced["ep"]
    r = await client.put(f"/api/v1/characters/{hid}/voice-cast", json={"provider": "upload"})
    assert r.json()["provider"] == "upload"
    job = (await client.post(f"/api/v1/episodes/{ep}/voice/synthesize")).json()
    assert job["result"] == {"synthesized": 0, "skipped": 1, "warnings": []}

    # ElevenLabs обрано, але ключа немає → задача падає, а не мовчки озвучує Fake
    await client.put(f"/api/v1/characters/{hid}/voice-cast",
                     json={"provider": "elevenlabs", "voice_id": "abc"})
    job = (await client.post(f"/api/v1/lines/{voiced['line']['id']}/synthesize")).json()
    assert job["status"] == "failed" and "ELEVENLABS_API_KEY" in job["error"]

    casts = (await client.get(f"/api/v1/series/{voiced['series']['id']}/voice-casts")).json()
    assert casts == [{"character_id": hid, "character_name": "Їжачок", "provider": "elevenlabs",
                      "voice_id": "abc", "settings": {}}]
    assert (await client.put(f"/api/v1/characters/{hid}/voice-cast",
                             json={"provider": "sora"})).status_code == 422


async def test_upload_own_recording(client, voiced):  # US-003-03
    lid = voiced["line"]["id"]
    raw = tone_wav(1.2, silence_s=(1.0, 1.0))
    r = await client.post(f"/api/v1/lines/{lid}/upload",
                          files={"file": ("phone.wav", raw, "audio/wav")})
    assert r.status_code == 202
    job = r.json()
    assert job["status"] == "done", job
    assert job["result"]["duration_s"] == pytest.approx(1.2, abs=0.15)  # тишу обрізано
    [line] = (await client.get(f"/api/v1/episodes/{voiced['ep']}/lines")).json()
    assert line["clips"][0]["provider"] == "upload" and line["clips"][0]["commercial_ok"]


async def test_upload_validation(client, voiced):
    lid = voiced["line"]["id"]
    r = await client.post(f"/api/v1/lines/{lid}/upload",
                          files={"file": ("notes.txt", b"hello", "text/plain")})
    assert r.status_code == 415
    r = await client.post(f"/api/v1/lines/{lid}/upload",
                          files={"file": ("broken.mp3", b"not audio", "audio/mpeg")})
    assert r.json()["status"] == "failed"


async def test_line_crud(client, voiced):
    ep, shot_id = voiced["ep"], voiced["line"]["shot_id"]
    r = await client.post(f"/api/v1/shots/{shot_id}/lines",
                          json={"text": "А де мій листок?", "emotion": "curious"})
    assert r.status_code == 201
    new = r.json()
    assert new["order"] == 1 and new["character_id"] is None
    r = await client.patch(f"/api/v1/lines/{new['id']}",
                           json={"character_id": voiced["hedge"]["id"], "text": "Де листок?"})
    assert r.json()["text"] == "Де листок?" and r.json()["character_id"] == voiced["hedge"]["id"]

    await client.post(f"/api/v1/lines/{new['id']}/synthesize")
    assert (await client.delete(f"/api/v1/lines/{new['id']}")).status_code == 204
    assert len((await client.get(f"/api/v1/episodes/{ep}/lines")).json()) == 1

    other = (await client.post("/api/v1/series", json={"title": "Інший"})).json()
    foreign = (await client.post(f"/api/v1/series/{other['id']}/characters",
                                 json={"name": "Чужий"})).json()
    r = await client.post(f"/api/v1/shots/{shot_id}/lines",
                          json={"text": "x", "character_id": foreign["id"]})
    assert r.status_code == 422


async def test_srt(client, voiced):  # FR-003-05
    ep = voiced["ep"]
    await client.post(f"/api/v1/episodes/{ep}/voice/synthesize")
    r = await client.get(f"/api/v1/episodes/{ep}/subtitles.srt")
    assert r.status_code == 200 and "episode_01.srt" in r.headers["content-disposition"]
    shots = (await client.get(f"/api/v1/episodes/{ep}/shots")).json()["shots"]
    start = shots[0]["duration_s"] + 0.3  # репліка в другому шоті
    lines = r.text.splitlines()
    assert lines[0] == "1" and lines[2] == "Ой, вже ранок!"
    _, m, rest = lines[1].split(" --> ")[0].split(":")
    assert float(rest.replace(",", ".")) + int(m) * 60 == pytest.approx(start)


async def test_normalize_preview(client):
    r = await client.post("/api/v1/voice/normalize", json={"text": "Мені 5 рокiв", "emotion": ""})
    assert r.json()["text"].startswith("Мені п")


async def test_providers_list(client):
    assert (await client.get("/api/v1/voice/providers")).json() == ["fake", "upload"]
