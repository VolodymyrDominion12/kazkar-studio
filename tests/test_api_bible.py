"""FR-001-01: CRUD персонажів і локацій (T6)."""

import pytest


@pytest.mark.parametrize(
    ("plural", "single", "extra_field"),
    [("characters", "characters", "look_md"), ("locations", "locations", "description_md")],
)
async def test_bible_crud(client, series, plural, single, extra_field):
    base = f"/api/v1/series/{series['id']}/{plural}"
    r = await client.post(base, json={"name": "Перший", extra_field: "опис"})
    assert r.status_code == 201
    obj = r.json()
    assert obj["series_id"] == series["id"] and obj[extra_field] == "опис"

    r = await client.patch(f"/api/v1/{single}/{obj['id']}", json={"name": "Оновлений"})
    assert r.json()["name"] == "Оновлений" and r.json()[extra_field] == "опис"

    assert [o["name"] for o in (await client.get(base)).json()] == ["Оновлений"]
    assert (await client.delete(f"/api/v1/{single}/{obj['id']}")).status_code == 204
    assert (await client.get(f"/api/v1/{single}/{obj['id']}")).status_code == 404
    assert (await client.get(base)).json() == []


async def test_bible_requires_existing_series(client):
    assert (await client.post("/api/v1/series/999/characters", json={"name": "x"})).status_code == 404
    assert (await client.get("/api/v1/series/999/locations")).status_code == 404


async def test_character_name_required(client, series):
    r = await client.post(f"/api/v1/series/{series['id']}/characters", json={"name": ""})
    assert r.status_code == 422
