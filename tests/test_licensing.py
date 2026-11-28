"""Spec 010: license_check (FR-010-07), шлюз публікації (ст. 6), журнал CSV (FR-010-08)."""

import csv
import io

import pytest
from sqlalchemy import select, update

from app.main import app
from app.models import AudioClip, Provenance, ProviderAccount, ReferenceImage
from app.pipeline.stages import ORDER, Stage


async def approve(client, ep, *stages):
    for s in stages:
        r = await client.post(f"/api/v1/episodes/{ep}/stages/{s}/approve")
        assert r.status_code == 200, (s, r.text)


@pytest.fixture
async def made(client, series):
    """Серія з аніматиком на Fake-провайдерах; герой має затверджений портрет (референс)."""
    sid = series["id"]
    c = (await client.post(f"/api/v1/series/{sid}/characters", json={"name": "Їжачок"})).json()
    job = (await client.post(f"/api/v1/characters/{c['id']}/portrait",
                             json={"variants": 1})).json()
    ref_id = job["result"]["created"][0]
    await client.patch(f"/api/v1/refs/{ref_id}", json={"approved": True})
    ep = (await client.post(f"/api/v1/series/{sid}/episodes",
                            json={"title": "Л", "target_duration_s": 9})).json()["id"]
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
    await approve(client, ep, Stage.ANIMATIC)
    await client.post(f"/api/v1/episodes/{ep}/generation/run")  # spec 006: дублі руху
    for t in (await client.get(f"/api/v1/episodes/{ep}/takes")).json():
        if t["status"] == "done":
            await client.post(f"/api/v1/takes/{t['id']}/select")
    await approve(client, ep, Stage.GENERATION)
    await client.post(f"/api/v1/episodes/{ep}/final/render")  # spec 007: фінальний рендер
    await approve(client, ep, Stage.ASSEMBLY)
    async with app.state.test_sessions() as db:
        ref = await db.get(ReferenceImage, ref_id)
    return {"ep": ep, "ref_asset": ref.asset_id}


async def make_all_real(provider="fal"):
    """Імітуємо справжні комерційні генерації замість Fake."""
    async with app.state.test_sessions() as db:
        await db.execute(update(Provenance).where(Provenance.provider == "fake")
                         .values(provider=provider, commercial_ok=True, plan=""))
        await db.commit()


async def check(client, ep):
    return (await client.get(f"/api/v1/episodes/{ep}/license-check")).json()


async def test_fake_assets_block_publish(client, made):  # FR-010-07, ст. 6
    ep = made["ep"]
    res = await check(client, ep)
    assert res["ok"] is False and res["errors"] > 0
    assert all("Fake" in i["reason"] for i in res["issues"])
    kinds = {i["kind"] for i in res["issues"]}
    assert {"image", "audio"} <= kinds  # кадри й озвучка з графа аніматика
    assert made["ref_asset"] in {i["asset_id"] for i in res["issues"]}  # референс біблії

    r = await client.post(f"/api/v1/episodes/{ep}/stages/publish/approve")
    assert r.status_code == 409 and "Ліцензійна перевірка" in r.json()["detail"]


async def test_clean_episode_can_publish(client, made):
    ep = made["ep"]
    await make_all_real()
    res = await check(client, ep)
    assert res == {"ok": True, "errors": 0, "warnings": 0, "issues": []}
    r = await client.post(f"/api/v1/episodes/{ep}/stages/publish/approve")
    assert r.status_code == 409 and "не опубліковано" in r.json()["detail"]  # spec 009
    from test_api_publish import connect

    await connect(client)
    pub = (await client.post(f"/api/v1/episodes/{ep}/publications")).json()
    await client.patch(f"/api/v1/publications/{pub['id']}",
                       json={"made_for_kids": True, "synthetic": False, "privacy": "public"})
    job = (await client.post(f"/api/v1/publications/{pub['id']}/publish")).json()
    assert job["status"] == "done", job
    await approve(client, ep, Stage.PUBLISH)
    stages = (await client.get(f"/api/v1/episodes/{ep}/stages")).json()
    assert stages[ORDER.index(Stage.PUBLISH)]["status"] == "approved"


async def test_noncommercial_reference_found_deep_in_graph(client, made):
    """Некомерційний портрет героя «прослизнув» у кадр через APPROVED_REFS."""
    ep = made["ep"]
    await make_all_real()
    async with app.state.test_sessions() as db:
        await db.execute(update(Provenance).where(Provenance.asset_id == made["ref_asset"])
                         .values(commercial_ok=False, license="flux-1-dev-non-commercial"))
        await db.commit()
    res = await check(client, ep)
    [issue] = res["issues"]
    assert issue["asset_id"] == made["ref_asset"] and issue["severity"] == "error"
    assert "flux-1-dev-non-commercial" in issue["reason"]


async def test_account_plan_and_territories(client, made):  # FR-010-06
    ep = made["ep"]
    await make_all_real()
    async with app.state.test_sessions() as db:
        clip_asset = (await db.scalars(select(AudioClip.asset_id))).first()
        await db.execute(update(Provenance).where(Provenance.asset_id == clip_asset)
                         .values(provider="elevenlabs", plan="free"))
        await db.commit()
    [issue] = (await check(client, ep))["issues"]
    assert issue["provider"] == "elevenlabs" and "Тариф «free»" in issue["reason"]

    async with app.state.test_sessions() as db:  # той самий дубль, але зроблений на Starter
        await db.execute(update(Provenance).where(Provenance.asset_id == clip_asset)
                         .values(plan="starter"))
        await db.commit()
    assert (await check(client, ep))["ok"] is True

    accounts = (await client.get("/api/v1/provider-accounts")).json()
    fal = next(a for a in accounts if a["provider"] == "fal")
    r = await client.patch(f"/api/v1/provider-accounts/{fal['id']}",
                           json={"territory_restrictions": ["EU"], "notes": "тест"})
    assert r.json()["territory_restrictions"] == ["EU"]
    res = await check(client, ep)
    assert res["ok"] is True and res["warnings"] > 0
    assert all(i["severity"] == "warning" for i in res["issues"])


async def test_seeded_accounts(client):  # FR-010-06: дані з PROVIDERS.md
    accounts = {a["provider"]: a for a in (await client.get("/api/v1/provider-accounts")).json()}
    assert accounts["elevenlabs"]["plan"] == "free" and not accounts["elevenlabs"]["commercial_ok"]
    assert accounts["minimax-h3"]["territory_restrictions"] == ["EU", "US", "UK", "KR"]
    assert accounts["anthropic"]["commercial_ok"] and not accounts["fake"]["commercial_ok"]


async def test_provenance_csv(client, made):  # FR-010-08
    r = await client.get(f"/api/v1/episodes/{made['ep']}/provenance.csv")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    assert r.text.startswith("﻿")
    rows = list(csv.DictReader(io.StringIO(r.text.lstrip("﻿"))))
    assert rows and set(rows[0]) >= {"asset_id", "provider", "model", "plan", "license",
                                     "cost_usd", "prompt", "negative_prompt", "seed"}
    kinds = {row["kind"] for row in rows}
    assert {"image", "audio", "video"} <= kinds
    frame_rows = [row for row in rows if row["shot_code"] and row["kind"] == "image"]
    assert frame_rows and frame_rows[0]["negative_prompt"]
    assert any(row["prompt"] == "Ой, вже ранок!" for row in rows)  # кирилиця без втрат


async def test_plan_recorded_in_provenance(client, series):  # FR-010-02
    async with app.state.test_sessions() as db:
        await db.execute(update(ProviderAccount).where(ProviderAccount.provider == "fake")
                         .values(plan="test-plan"))
        await db.commit()
    c = (await client.post(f"/api/v1/series/{series['id']}/characters",
                           json={"name": "Сова"})).json()
    await client.post(f"/api/v1/characters/{c['id']}/portrait", json={"variants": 1})
    async with app.state.test_sessions() as db:
        p = (await db.scalars(select(Provenance))).first()
    assert p.plan == "test-plan" and p.created_at is not None
