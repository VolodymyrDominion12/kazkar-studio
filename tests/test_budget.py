"""Spec 010: агрегати (FR-010-03), ліміти й needs_confirmation (FR-010-04), множник (FR-010-05)."""

from datetime import datetime

import pytest

from app import budget
from app.config import get_settings
from app.main import app
from app.models import CostEntry, Render


def test_month_range():
    assert budget.month_range("2026-11") == (datetime(2026, 11, 1), datetime(2026, 12, 1))
    assert budget.month_range("2026-12") == (datetime(2026, 12, 1), datetime(2027, 1, 1))


def test_cost_per_minute():
    assert budget.cost_per_minute(6.0, 90) == 4.0
    assert budget.cost_per_minute(1.0, 0) is None


async def add_cost(usd: float, episode_id: int | None = None, provider: str = "kling") -> None:
    async with app.state.test_sessions() as db:
        db.add(CostEntry(provider=provider, amount_usd=usd, episode_id=episode_id))
        await db.commit()


@pytest.fixture
def env(monkeypatch):
    def apply(**kv):
        for k, v in kv.items():
            monkeypatch.setenv(k, v)
        get_settings.cache_clear()
    yield apply
    get_settings.cache_clear()


async def test_estimates_are_zero_for_fake_providers(client, series):
    async with app.state.test_sessions() as db:
        assert await budget.estimate_job(db, "assets.portrait", None,
                                         {"character_id": 1, "variants": 4}) == 0
        assert await budget.estimate_job(db, "animatic.render", 1, {}) == 0


async def test_estimates_for_real_providers(client, series, env):
    env(FAL_KEY="k", ANTHROPIC_API_KEY="k", ELEVENLABS_API_KEY="k")
    c = (await client.post(f"/api/v1/series/{series['id']}/characters",
                           json={"name": "Їжачок"})).json()
    async with app.state.test_sessions() as db:
        portrait = await budget.estimate_job(db, "assets.portrait", None,
                                             {"character_id": c["id"], "variants": 4})
        turnaround = await budget.estimate_job(db, "assets.turnaround", None, {"count": 10})
        script = await budget.estimate_job(db, "script.generate", None, {"idea": "x" * 300})
    assert portrait == pytest.approx(4 * 0.005)  # без референсів — Klein 4B
    assert turnaround == pytest.approx(10 * 0.15)  # з еталоном — Nano Banana
    # Opus 5.5: (1500 + 100) вхідних × $4/M + 3000 вихідних × $20/M
    assert script == pytest.approx((1600 * 4 + 3000 * 20) / 1e6, abs=1e-4)


async def test_over_limit_needs_confirmation(client, series, monkeypatch):  # FR-010-04
    async def pricey(*a, **k):
        return 5.0
    monkeypatch.setattr(budget, "estimate_job", pricey)
    await client.put("/api/v1/budget/limits",
                     json={"monthly_limit_usd": 40, "episode_limit_usd": 15})
    await add_cost(36.5)
    c = (await client.post(f"/api/v1/series/{series['id']}/characters",
                           json={"name": "Їжачок"})).json()

    job = (await client.post(f"/api/v1/characters/{c['id']}/portrait",
                             json={"variants": 1})).json()
    assert job["status"] == "needs_confirmation"
    assert job["result"]["estimate_usd"] == 5.0 and "місячний ліміт" in job["result"]["reason"]
    assert (await client.get(f"/api/v1/characters/{c['id']}/refs")).json() == []  # не стартувала

    confirmed = (await client.post(f"/api/v1/jobs/{job['id']}/confirm")).json()
    assert confirmed["status"] == "done"
    assert len((await client.get(f"/api/v1/characters/{c['id']}/refs")).json()) == 1
    assert (await client.post(f"/api/v1/jobs/{job['id']}/confirm")).status_code == 409

    job2 = (await client.post(f"/api/v1/characters/{c['id']}/portrait")).json()
    assert (await client.post(f"/api/v1/jobs/{job2['id']}/cancel")).json()["status"] == "cancelled"
    pending = (await client.get("/api/v1/jobs", params={"status": "cancelled"})).json()
    assert [j["id"] for j in pending] == [job2["id"]]


async def test_episode_limit(client, episode, monkeypatch):
    async def pricey(*a, **k):
        return 3.0
    monkeypatch.setattr(budget, "estimate_job", pricey)
    await client.put("/api/v1/budget/limits",
                     json={"monthly_limit_usd": 1000, "episode_limit_usd": 15})
    await add_cost(13.0, episode_id=episode["id"])
    await client.post(f"/api/v1/episodes/{episode['id']}/stages/world/approve")
    job = (await client.post(f"/api/v1/episodes/{episode['id']}/script/generate",
                             json={"idea": "Ідея серії"})).json()
    assert job["status"] == "needs_confirmation" and "ліміт серії" in job["result"]["reason"]


async def test_summary_and_cost_per_minute(client, episode):  # FR-010-03
    ep = episode["id"]
    await add_cost(1.5, episode_id=ep, provider="kling")
    await add_cost(0.5, episode_id=ep, provider="elevenlabs")
    await add_cost(0.25, provider="fal")  # біблія серіалу — без серії
    async with app.state.test_sessions() as db:
        db.add(Render(episode_id=ep, kind="animatic", duration_s=30.0, settings={}))
        await db.commit()
    s = (await client.get("/api/v1/budget")).json()
    assert s["spent_usd"] == pytest.approx(2.25)
    assert [p["provider"] for p in s["by_provider"]] == ["kling", "elevenlabs", "fal"]
    [row] = s["episodes"]
    assert row["spent_usd"] == pytest.approx(2.0) and row["duration_s"] == 30.0
    assert row["cost_per_minute_usd"] == pytest.approx(4.0)
    assert s["remaining_usd"] == pytest.approx(40 - 2.25)

    other = (await client.get("/api/v1/budget", params={"month": "2020-01"})).json()
    assert other["spent_usd"] == 0
    epb = (await client.get(f"/api/v1/episodes/{ep}/budget")).json()
    assert epb["cost_per_minute_usd"] == pytest.approx(4.0) and epb["remaining_usd"] == 13.0
    assert (await client.get("/api/v1/budget", params={"month": "11-2026"})).status_code == 422


async def test_take_multipliers(client, series):  # FR-010-05
    c = (await client.post(f"/api/v1/series/{series['id']}/characters",
                           json={"name": "Їжачок"})).json()
    job = (await client.post(f"/api/v1/characters/{c['id']}/portrait",
                             json={"variants": 1})).json()
    assert job["status"] == "done"
    sid = series["id"]
    ep = (await client.post(f"/api/v1/series/{sid}/episodes",
                            json={"title": "М", "target_duration_s": 9})).json()["id"]
    await client.post(f"/api/v1/episodes/{ep}/script/versions", json={"text_md": "x"})
    for st in ("world", "script"):
        await client.post(f"/api/v1/episodes/{ep}/stages/{st}/approve")
    await client.post(f"/api/v1/episodes/{ep}/shots/generate")
    for st in ("shotlist", "voice", "assets"):
        await client.post(f"/api/v1/episodes/{ep}/stages/{st}/approve")
    await client.post(f"/api/v1/episodes/{ep}/storyboard/frames", json={"variants": 3})
    await client.post(f"/api/v1/episodes/{ep}/lines/sync")
    [line] = (await client.get(f"/api/v1/episodes/{ep}/lines")).json()
    for _ in range(2):
        await client.post(f"/api/v1/lines/{line['id']}/synthesize")
    m = (await client.get("/api/v1/budget/take-multipliers")).json()
    assert m["frames"] == {"fake-gradient": 3.0}  # 9 кадрів / 3 шоти з обраним
    assert m["voice"] == {"fake-tone": 2.0}
    async with app.state.test_sessions() as db:
        assert await budget.video_take_multiplier(db, "kling-3") == 2.0


async def test_limits_validation(client):
    assert (await client.put("/api/v1/budget/limits",
                             json={"monthly_limit_usd": -1, "episode_limit_usd": 1})).status_code == 422
