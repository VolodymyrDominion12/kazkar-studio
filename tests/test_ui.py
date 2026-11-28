"""UI-сторінки: головна (FR-001-06), біблія серіалу (T6), канбан серії (T7)."""


async def test_home_lists_series_and_episodes(client, series, episode):  # FR-001-06
    r = await client.get("/")
    assert r.status_code == 200
    assert "Пригоди Їжачка" in r.text
    assert f'href="/episodes/{episode["id"]}"' in r.text


async def test_series_page_shows_bible(client, series):
    await client.post(f"/api/v1/series/{series['id']}/characters", json={"name": "Колючка"})
    await client.post(f"/api/v1/series/{series['id']}/locations", json={"name": "Нора під дубом"})
    r = await client.get(f"/series/{series['id']}")
    assert r.status_code == 200
    assert "Колючка" in r.text and "Нора під дубом" in r.text
    assert (await client.get("/series/999")).status_code == 404


async def test_episode_kanban_page(client, episode):
    r = await client.get(f"/episodes/{episode['id']}")
    assert r.status_code == 200
    assert "Аніматик (шлюз)" in r.text
    assert r.text.count("Затвердити") == 11
    assert (await client.get("/episodes/999")).status_code == 404


async def test_kanban_approve_and_reopen_via_htmx(client, episode):
    url = f"/episodes/{episode['id']}/stages"
    r = await client.post(f"{url}/world/approve")
    assert r.status_code == 200 and 'id="kanban"' in r.text
    assert "<html" not in r.text  # лише фрагмент для HTMX-заміни
    stages = (await client.get(f"/api/v1/episodes/{episode['id']}/stages")).json()
    assert stages[0]["status"] == "approved"

    await client.post(f"{url}/world/reopen")
    stages = (await client.get(f"/api/v1/episodes/{episode['id']}/stages")).json()
    assert stages[0]["status"] == "draft"


async def test_kanban_shows_gate_error(client, episode):
    r = await client.post(f"/episodes/{episode['id']}/stages/generation/approve")
    assert r.status_code == 200
    assert "Спершу затвердіть" in r.text
    stages = (await client.get(f"/api/v1/episodes/{episode['id']}/stages")).json()
    assert stages[7]["status"] == "not_started"
