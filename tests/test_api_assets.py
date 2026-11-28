"""Spec 004 через HTTP: портрет, ескіз, розгортка, затвердження, APPROVED_REFS (FakeImage)."""

import pytest
from sqlalchemy import select

from app.assets.service import approved_refs
from app.main import app
from app.models import CostEntry, Provenance
from app.providers.fake import png


def db_session():
    return app.state.test_sessions()


@pytest.fixture
async def hedge(client, series):
    r = await client.post(f"/api/v1/series/{series['id']}/characters",
                          json={"name": "Їжачок", "look_md": "руда шапочка",
                                "palette": ["#C0392B", "#2e86c1"]})
    assert r.status_code == 201
    return r.json()


async def test_palette_validation(client, series, hedge):  # FR-004-02
    assert hedge["palette"] == ["#C0392B", "#2e86c1"]
    r = await client.post(f"/api/v1/series/{series['id']}/characters",
                          json={"name": "X", "palette": ["red"]})
    assert r.status_code == 422


async def test_generate_portrait_variants(client, hedge):  # US-004-01
    job = (await client.post(f"/api/v1/characters/{hedge['id']}/portrait",
                             json={"variants": 3})).json()
    assert job["status"] == "done", job
    assert len(job["result"]["created"]) == 3
    refs = (await client.get(f"/api/v1/characters/{hedge['id']}/refs")).json()
    assert [r["angle"] for r in refs] == ["портрет 1", "портрет 2", "портрет 3"]
    assert all(not r["approved"] and r["provider"] == "fake" for r in refs)

    img = await client.get(f"/api/v1/refs/{refs[0]['id']}/file")
    assert img.headers["content-type"] == "image/png" and img.content[:4] == b"\x89PNG"

    async with db_session() as db:
        provs = (await db.scalars(select(Provenance))).all()
        costs = (await db.scalars(select(CostEntry))).all()
    assert len(provs) == 3 and "руда шапочка" in provs[0].prompt and "#C0392B" in provs[0].prompt
    assert len(costs) == 3


async def test_upload_sketch(client, hedge):  # US-004-01
    r = await client.post(f"/api/v1/characters/{hedge['id']}/refs/upload",
                          files={"file": ("sketch.png", png(32, 32, 9), "image/png")})
    assert r.status_code == 201
    ref = r.json()
    assert ref["source"] == "upload" and ref["commercial_ok"] and ref["angle"] == "ескіз"
    r = await client.post(f"/api/v1/characters/{hedge['id']}/refs/upload",
                          files={"file": ("x.gif", b"GIF89a....", "image/gif")})
    assert r.status_code == 415


async def test_approved_sketch_feeds_portrait(client, hedge):
    sketch = (await client.post(f"/api/v1/characters/{hedge['id']}/refs/upload",
                                files={"file": ("s.png", png(8, 8, 1), "image/png")})).json()
    await client.patch(f"/api/v1/refs/{sketch['id']}", json={"approved": True})
    await client.post(f"/api/v1/characters/{hedge['id']}/portrait", json={"variants": 1})
    async with db_session() as db:
        last = (await db.scalars(select(Provenance).order_by(Provenance.asset_id.desc()))).first()
    assert len(last.ref_asset_ids) == 1  # ескіз пішов референсом


async def test_turnaround_requires_approved_base(client, hedge):  # US-004-02
    job = (await client.post(f"/api/v1/characters/{hedge['id']}/portrait",
                             json={"variants": 1})).json()
    base = job["result"]["created"][0]
    r = await client.post(f"/api/v1/characters/{hedge['id']}/turnaround",
                          json={"base_ref_id": base})
    assert r.status_code == 409

    await client.patch(f"/api/v1/refs/{base}", json={"approved": True})
    job = (await client.post(f"/api/v1/characters/{hedge['id']}/turnaround",
                             json={"base_ref_id": base, "count": 12})).json()
    assert job["status"] == "done" and len(job["result"]["created"]) == 12
    refs = (await client.get(f"/api/v1/characters/{hedge['id']}/refs")).json()
    assert refs[1]["angle"] == "front view, full body"
    assert (await client.post(f"/api/v1/characters/{hedge['id']}/turnaround",
                              json={"base_ref_id": base, "count": 21})).status_code == 422


async def test_approve_and_dataset_check(client, hedge):  # US-004-03, FR-004-03
    job = (await client.post(f"/api/v1/characters/{hedge['id']}/portrait",
                             json={"variants": 3})).json()
    for rid in job["result"]["created"]:
        r = await client.patch(f"/api/v1/refs/{rid}", json={"approved": True})
        assert r.json()["approved"] is True
    check = (await client.get(f"/api/v1/characters/{hedge['id']}/dataset-check")).json()
    assert check["approved"] == 3
    assert any("15" in w for w in check["warnings"])
    assert any("plain light" in w for w in check["warnings"])  # 3 кадри на одному фоні

    rid = job["result"]["created"][0]
    assert (await client.delete(f"/api/v1/refs/{rid}")).status_code == 204
    assert len((await client.get(f"/api/v1/characters/{hedge['id']}/refs")).json()) == 2


async def test_location_refs(client, series):
    loc = (await client.post(f"/api/v1/series/{series['id']}/locations",
                             json={"name": "Нора під дубом"})).json()
    job = (await client.post(f"/api/v1/locations/{loc['id']}/generate",
                             json={"variants": 2})).json()
    assert job["status"] == "done"
    refs = (await client.get(f"/api/v1/locations/{loc['id']}/refs")).json()
    assert len(refs) == 2 and all(r["location_id"] == loc["id"] for r in refs)
    r = await client.post(f"/api/v1/locations/{loc['id']}/refs/upload",
                          files={"file": ("bg.png", png(8, 8, 2), "image/png")})
    assert r.status_code == 201


async def test_approved_refs_round_robin_and_limit(client, series, hedge):  # US-004-03
    owl = (await client.post(f"/api/v1/series/{series['id']}/characters",
                             json={"name": "Сова"})).json()
    loc = (await client.post(f"/api/v1/series/{series['id']}/locations",
                             json={"name": "Ліс"})).json()
    ids = {}
    for who, url in (("h", f"/api/v1/characters/{hedge['id']}/portrait"),
                     ("o", f"/api/v1/characters/{owl['id']}/portrait"),
                     ("l", f"/api/v1/locations/{loc['id']}/generate")):
        ids[who] = (await client.post(url, json={"variants": 8})).json()["result"]["created"]
    for group in ids.values():
        for rid in group[:7]:
            await client.patch(f"/api/v1/refs/{rid}", json={"approved": True})

    async with db_session() as db:
        refs = await approved_refs(db, [hedge["id"], owl["id"]], loc["id"])
        only_loc = await approved_refs(db, [], loc["id"])
    assert len(refs) == 14  # ліміт
    assert [r.character_id for r in refs[:4]] == [hedge["id"], owl["id"], hedge["id"], owl["id"]]
    assert all(r.approved for r in refs)
    assert len(only_loc) == 7 and all(r.location_id == loc["id"] for r in only_loc)


async def test_shot_refs_endpoint(client, series, episode, hedge):
    ep = episode["id"]
    await client.post(f"/api/v1/series/{series['id']}/locations", json={"name": "Нора під дубом"})
    for s in ("world", "script"):
        await client.post(f"/api/v1/episodes/{ep}/script/versions", json={"text_md": "x"})
        await client.post(f"/api/v1/episodes/{ep}/stages/{s}/approve")
    await client.post(f"/api/v1/episodes/{ep}/shots/generate")
    shots = (await client.get(f"/api/v1/episodes/{ep}/shots")).json()["shots"]
    job = (await client.post(f"/api/v1/characters/{hedge['id']}/portrait",
                             json={"variants": 1})).json()
    await client.patch(f"/api/v1/refs/{job['result']['created'][0]}", json={"approved": True})
    refs = (await client.get(f"/api/v1/shots/{shots[1]['id']}/refs")).json()
    assert [r["character_id"] for r in refs] == [hedge["id"]]


async def test_image_models_info(client):  # FR-004-04
    info = (await client.get("/api/v1/image/models")).json()
    assert info["provider"] == "fake" and info["models"][0]["commercial_ok"] is True
