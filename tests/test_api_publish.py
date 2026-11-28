"""Spec 009 через HTTP (FakePublisher, Fake LLM): канал, метадані, перевірки, квота, статуси."""

import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.main import app
from app.models import PublishAccount, Short
from app.pipeline.stages import Stage
from app.providers.fake import FakePublisher
from test_api_generation import approve
from test_api_shorts import assembled
from test_licensing import make_all_real


async def connect(client):
    r = await client.get("/publish/youtube/connect")
    assert r.status_code == 303 and "state=" in r.headers["location"]
    cb = r.headers["location"].replace("http://localhost:8000", "")
    r = await client.get(cb)
    assert r.status_code == 303 and r.headers["location"].startswith("/settings")


@pytest.fixture
async def ready(client, series):
    data = await assembled(client, series)
    await approve(client, data["ep"], Stage.ASSEMBLY)
    return data


async def draft(client, ep, **body):
    r = await client.post(f"/api/v1/episodes/{ep}/publications", json=body or None)
    assert r.status_code == 201, r.text
    return r.json()


def future(hours=26) -> str:  # локальний час форми (PUBLISH_TIMEZONE = Europe/Kyiv)
    return (datetime.now(ZoneInfo("Europe/Kyiv")) + timedelta(hours=hours)).strftime(
        "%Y-%m-%dT%H:%M")


async def test_connect_channel_tokens_outside_db(client):  # US-009-01, ст. 8
    acc = (await client.get("/api/v1/publish/account")).json()
    assert acc["connected"] is False and acc["real"] is False
    bad = await client.get("/publish/youtube/callback", params={"code": "fake-code",
                                                                "state": "forged"})
    assert bad.status_code == 400
    await connect(client)
    acc = (await client.get("/api/v1/publish/account")).json()
    assert acc["connected"] and acc["channel_title"].startswith("Тестовий канал")
    async with app.state.test_sessions() as db:
        row = await db.scalar(select(PublishAccount))
        path = Path(row.token_ref)
        assert path == Path(get_settings().youtube_token_file) and "refresh" not in row.token_ref
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert "fake-refresh" in path.read_text()
    assert next(p["id"] for p in (await client.get("/api/v1/publish/playlists")).json()) == \
        "PLfake-main"
    acc = (await client.post("/api/v1/publish/account/disconnect")).json()
    assert acc["connected"] is False and "fake-refresh" not in path.read_text()


async def test_full_publication_flow(client, ready):  # US-009-02..04, FR-009-01..06
    ep = ready["ep"]
    pub = await draft(client, ep)
    probs = " | ".join(pub["problems"])
    assert "Створено для дітей" in probs and "синтетичний" in probs  # FR-009-02/03
    assert "не підключено" in probs and "Ліцензія: асет #" in probs  # FR-009-04
    assert pub["made_for_kids"] is None and pub["synthetic_suggested"] is False
    assert "мальований" in pub["synthetic_hint"]

    job = (await client.post(f"/api/v1/publications/{pub['id']}/suggest")).json()
    assert job["status"] == "done", job
    pub = (await client.get(f"/api/v1/publications/{pub['id']}")).json()
    assert pub["title"].startswith("Рух") and "казка" in pub["tags"] and pub["description"]

    when = future()
    r = await client.patch(f"/api/v1/publications/{pub['id']}", json={
        "made_for_kids": True, "synthetic": False, "publish_at": when,
        "playlist_id": "PLfake-main", "tags": ["#казка", "Казка", "для дітей"]})
    pub = r.json()
    assert pub["tags"] == ["казка", "для дітей"] and pub["publish_at_local"] == when
    assert (await client.get(f"/api/v1/episodes/{ep}/stages")).json()[-1]["status"] == "draft"
    r = await client.post(f"/api/v1/publications/{pub['id']}/thumbnail/frame", json={"at_s": 1})
    assert r.json()["thumbnail_source"] == "frame"
    thumb = await client.get(f"/api/v1/publications/{pub['id']}/thumbnail")
    assert thumb.content[:2] == b"\xff\xd8"

    await connect(client)
    r = await client.post(f"/api/v1/publications/{pub['id']}/publish")
    assert r.status_code == 409  # Fake-асети серії — некомерційні
    detail = r.json()["detail"]
    assert detail["message"] == "Публікацію заблоковано" and all(
        p.startswith("Ліцензія") for p in detail["problems"])

    await make_all_real()
    job = (await client.post(f"/api/v1/publications/{pub['id']}/publish")).json()
    assert job["status"] == "done", job
    assert job["result"]["status"] == "scheduled"
    pub = (await client.get(f"/api/v1/publications/{pub['id']}")).json()
    vid = pub["video_id"]
    assert pub["status"] == "scheduled" and pub["url"] == f"https://youtu.be/{vid}"
    assert pub["remote"]["thumbnail_set"] and pub["remote"]["playlist_added"]
    sent = FakePublisher.videos[vid]
    assert sent["meta"].made_for_kids is True and sent["meta"].synthetic is False
    assert sent["meta"].privacy == "private"  # FR-009-05: розклад лише з private
    expected = datetime.fromisoformat(when).replace(tzinfo=ZoneInfo("Europe/Kyiv")).astimezone(UTC)
    assert sent["meta"].publish_at == expected.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert sent["thumbnail"][1] == "image/jpeg" and sent["playlists"] == ["PLfake-main"]

    q = (await client.get("/api/v1/publish/quota")).json()  # FR-009-06
    assert q["uploads"] == 1 and q["by_method"]["thumbnails.set"] == 50
    assert q["units"] == 1 + 50 + 50 + 1  # channels.list + обкладинка + плейлист + videos.list
    r = await client.patch(f"/api/v1/publications/{pub['id']}", json={"title": "x"})
    assert r.status_code == 409
    pub = (await client.post(f"/api/v1/publications/{pub['id']}/refresh")).json()
    assert pub["status"] == "scheduled"
    await approve(client, ep, Stage.PUBLISH)


async def test_publish_gate_and_validation(client, ready, monkeypatch):  # ст. 5, FR-009-05/06
    ep = ready["ep"]
    r = await client.post(f"/api/v1/episodes/{ep}/stages/publish/approve")
    assert r.status_code == 409
    await make_all_real()
    await connect(client)
    pub = await draft(client, ep)
    past = (datetime.now(ZoneInfo("Europe/Kyiv")) + timedelta(minutes=5)).strftime(
        "%Y-%m-%dT%H:%M")
    pub = (await client.patch(f"/api/v1/publications/{pub['id']}", json={
        "made_for_kids": False, "synthetic": True, "publish_at": past})).json()
    assert any("15 хв" in p for p in pub["problems"])
    monkeypatch.setenv("YOUTUBE_UPLOADS_PER_DAY", "0")
    get_settings.cache_clear()
    pub = (await client.patch(f"/api/v1/publications/{pub['id']}",
                              json={"clear_publish_at": True, "privacy": "public"})).json()
    assert pub["publish_at"] is None
    assert [p for p in pub["problems"] if "Ліміт завантажень" in p]
    monkeypatch.delenv("YOUTUBE_UPLOADS_PER_DAY")
    get_settings.cache_clear()
    job = (await client.post(f"/api/v1/publications/{pub['id']}/publish")).json()
    assert job["status"] == "done" and job["result"]["status"] == "published"
    assert job["result"]["url"].startswith("https://youtu.be/")


async def test_short_gets_link_to_full_episode(client, series, monkeypatch):  # FR-008-03
    monkeypatch.setenv("SHORTS_MIN_S", "2")
    get_settings.cache_clear()
    data = await assembled(client, series)
    ep = data["ep"]
    await approve(client, ep, Stage.ASSEMBLY)
    s = (await client.post(f"/api/v1/episodes/{ep}/shorts",
                           json={"start_s": 0, "end_s": 4})).json()
    assert (await client.post(f"/api/v1/shorts/{s['id']}/render")).json()["status"] == "done"
    await make_all_real()
    await connect(client)
    full = await draft(client, ep)
    await client.patch(f"/api/v1/publications/{full['id']}",
                       json={"made_for_kids": True, "synthetic": False, "privacy": "unlisted"})
    job = (await client.post(f"/api/v1/publications/{full['id']}/publish")).json()
    assert job["result"]["shorts_linked"] == 1
    vid = job["result"]["video_id"]
    async with app.state.test_sessions() as db:
        assert (await db.get(Short, s["id"])).related_video == f"https://youtu.be/{vid}"

    short_pub = await draft(client, ep, short_id=s["id"])
    await client.post(f"/api/v1/publications/{short_pub['id']}/suggest")
    sp = (await client.get(f"/api/v1/publications/{short_pub['id']}")).json()
    assert f"Повна серія: https://youtu.be/{vid}" in sp["description"] and "Shorts" in sp["tags"]
    await client.patch(f"/api/v1/publications/{short_pub['id']}",
                       json={"made_for_kids": True, "synthetic": False})
    job = (await client.post(f"/api/v1/publications/{short_pub['id']}/publish")).json()
    assert job["status"] == "done" and "/shorts/" in job["result"]["url"]
    get_settings.cache_clear()
