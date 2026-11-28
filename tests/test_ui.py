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


# --- Spec 002: сторінки сценарію й таблиці шотів -------------------------------------

async def _approve(client, ep_id, *stages):
    for s in stages:
        assert (await client.post(f"/api/v1/episodes/{ep_id}/stages/{s}/approve")).status_code == 200


async def test_script_page_locked_until_world_approved(client, episode):
    r = await client.get(f"/episodes/{episode['id']}/script")
    assert r.status_code == 200 and "Спершу затвердіть етап «Світ і стиль»" in r.text


async def test_script_generate_via_ui_and_job_fragment(client, episode):
    ep = episode["id"]
    await _approve(client, ep, "world")
    r = await client.post(f"/episodes/{ep}/script/generate", data={"idea": "Їжачок і листок"})
    assert r.status_code == 200 and "Генерація сценарію" in r.text and "готово" in r.text
    page = (await client.get(f"/episodes/{ep}/script")).text
    assert "Їжачок і листок" in page and "версія #" in page

    job = (await client.post(f"/api/v1/episodes/{ep}/script/generate",
                             json={"idea": "Ще одна ідея"})).json()
    frag = await client.get(f"/jobs/{job['id']}/fragment")
    assert frag.headers.get("HX-Refresh") == "true"


async def test_script_generate_ui_shows_gate_error(client, episode):
    r = await client.post(f"/episodes/{episode['id']}/script/generate", data={"idea": "Ідея тут"})
    assert "Спершу затвердіть" in r.text


async def test_script_diff_and_age_check_ui(client, episode):
    ep = episode["id"]
    url = f"/api/v1/episodes/{ep}/script/versions"
    a = (await client.post(url, json={"text_md": "Старий рядок"})).json()
    b = (await client.post(url, json={"text_md": "Новий рядок про кров"})).json()
    page = (await client.get(f"/episodes/{ep}/script", params={"a": a["id"], "b": b["id"]})).text
    assert '<span class="del">-Старий рядок</span>' in page
    assert '<span class="add">+Новий рядок про кров</span>' in page

    r = await client.post(f"/script-versions/{b['id']}/age-check")
    assert "готово" in r.text
    page = (await client.get(f"/episodes/{ep}/script")).text
    assert "Можливо, лячно" in page


async def test_shots_page_flow(client, series, episode):
    ep = episode["id"]
    page = (await client.get(f"/episodes/{ep}/shots")).text
    assert "Спершу напишіть" in page

    await client.post(f"/api/v1/episodes/{ep}/script/versions", json={"text_md": "Сцена 1"})
    await _approve(client, ep, "world", "script")
    r = await client.post(f"/episodes/{ep}/shots/generate")
    assert "Розбивка на шоти" in r.text and "готово" in r.text

    page = (await client.get(f"/episodes/{ep}/shots")).text
    assert "S01_SH01" in page and "S01_SH03" in page and "хронометраж" in page

    shots = (await client.get(f"/api/v1/episodes/{ep}/shots")).json()["shots"]
    r = await client.post(f"/episodes/{ep}/shots/{shots[1]['id']}/move", data={"direction": "up"})
    assert r.headers.get("HX-Refresh") == "true"
    codes = [s["code"] for s in (await client.get(f"/api/v1/episodes/{ep}/shots")).json()["shots"]]
    assert codes == ["S01_SH02", "S01_SH01", "S01_SH03"]


async def test_episode_page_has_tabs(client, episode):
    page = (await client.get(f"/episodes/{episode['id']}")).text
    assert f'href="/episodes/{episode["id"]}/script"' in page
    assert f'href="/episodes/{episode["id"]}/shots"' in page


# --- Spec 003: сторінка озвучки -----------------------------------------------------------

async def test_voice_page_flow(client, series, episode):
    ep = episode["id"]
    hedge = (await client.post(f"/api/v1/series/{series['id']}/characters",
                               json={"name": "Їжачок"})).json()
    page = (await client.get(f"/episodes/{ep}/voice")).text
    assert "Озвучка відкривається після затвердження" in page

    await client.post(f"/api/v1/episodes/{ep}/script/versions", json={"text_md": "Сцена"})
    await _approve(client, ep, "world", "script")
    await client.post(f"/api/v1/episodes/{ep}/shots/generate")
    await _approve(client, ep, "shotlist")
    await client.post(f"/api/v1/episodes/{ep}/lines/sync")

    r = await client.post(f"/episodes/{ep}/voice/synthesize")
    assert "Озвучка серії" in r.text and "готово" in r.text
    page = (await client.get(f"/episodes/{ep}/voice")).text
    assert "Ой, вже ранок!" in page and "/api/v1/audio-clips/" in page and "subtitles.srt" in page

    r = await client.post(f"/characters/{hedge['id']}/voice-cast",
                          data={"provider": "upload", "voice_id": "", "stability": "0,4"})
    assert r.headers["HX-Refresh"] == "true"
    casts = (await client.get(f"/api/v1/series/{series['id']}/voice-casts")).json()
    assert casts[0]["provider"] == "upload" and casts[0]["settings"] == {"stability": 0.4}

    [line] = (await client.get(f"/api/v1/episodes/{ep}/lines")).json()
    r = await client.post(f"/lines/{line['id']}/synthesize")
    assert "власним записом" in r.text  # каст «мій запис» → синтез не запускається
    r = await client.patch(f"/api/v1/lines/{line['id']}", json={"character_id": ""})
    assert r.json()["character_id"] is None


async def test_voice_upload_via_ui(client, series, episode):
    from app.voice.audio import tone_wav

    ep = episode["id"]
    await client.post(f"/api/v1/episodes/{ep}/script/versions", json={"text_md": "Сцена"})
    await _approve(client, ep, "world", "script")
    await client.post(f"/api/v1/episodes/{ep}/shots/generate")
    await _approve(client, ep, "shotlist")
    await client.post(f"/api/v1/episodes/{ep}/lines/sync")
    [line] = (await client.get(f"/api/v1/episodes/{ep}/lines")).json()
    r = await client.post(f"/lines/{line['id']}/upload",
                          files={"file": ("rec.wav", tone_wav(1.0, silence_s=(0.5, 0.5)))})
    assert "Обробка запису" in r.text and "готово" in r.text


# --- Spec 004: картки персонажа й локації ---------------------------------------------------

async def test_character_card_flow(client, series):
    from app.providers.fake import png

    c = (await client.post(f"/api/v1/series/{series['id']}/characters",
                           json={"name": "Їжачок"})).json()
    assert f'href="/characters/{c["id"]}"' in (await client.get(f"/series/{series['id']}")).text

    r = await client.post(f"/characters/{c['id']}/card",
                          data={"name": "Їжачок", "look_md": "руда шапочка",
                                "palette": "C0392B, #2E86C1"})
    assert r.headers["HX-Refresh"] == "true"
    assert (await client.get(f"/api/v1/characters/{c['id']}")).json()["palette"] == [
        "#C0392B", "#2E86C1"]
    r = await client.post(f"/characters/{c['id']}/card", data={"name": "Ї", "palette": "red"})
    assert r.status_code == 422

    r = await client.post(f"/characters/{c['id']}/portrait", data={"variants": "2"})
    assert "Портрет героя" in r.text and "готово" in r.text
    r = await client.post(f"/characters/{c['id']}/refs/upload",
                          files={"file": ("s.png", png(8, 8, 1), "image/png")})
    assert r.headers["HX-Refresh"] == "true"
    r = await client.post(f"/characters/{c['id']}/refs/upload",
                          files={"file": ("s.gif", b"GIF89a", "image/gif")})
    assert "PNG" in r.text

    page = (await client.get(f"/characters/{c['id']}")).text
    assert page.count("/file\" loading=\"lazy\"") == 3 and "Датасет для LoRA" in page
    assert "#C0392B" in page and "fake-gradient" in page

    refs = (await client.get(f"/api/v1/characters/{c['id']}/refs")).json()
    await client.patch(f"/api/v1/refs/{refs[0]['id']}", json={"approved": True})
    r = await client.post(f"/characters/{c['id']}/turnaround",
                          data={"base_ref_id": str(refs[0]["id"]), "count": "3"})
    assert "Розгортка ракурсів" in r.text and "готово" in r.text
    assert "🔄 Розгортка" in (await client.get(f"/characters/{c['id']}")).text


async def test_location_card(client, series):
    loc = (await client.post(f"/api/v1/series/{series['id']}/locations",
                             json={"name": "Нора", "description_md": "тепле світло"})).json()
    r = await client.post(f"/locations/{loc['id']}/generate", data={"variants": "2"})
    assert "Кадри локації" in r.text and "готово" in r.text
    page = (await client.get(f"/locations/{loc['id']}")).text
    assert "тепле світло" in page and page.count('loading="lazy"') == 2
    assert "🔄 Розгортка" not in page
    assert (await client.get("/locations/999")).status_code == 404
    assert (await client.post("/shots/1/refs/upload",
                              files={"file": ("a.png", b"x")})).status_code == 404


# --- Spec 005: сторіборд і аніматик ----------------------------------------------------------

async def test_storyboard_page_full_flow(client, series):
    from app.voice.audio import tone_wav

    sid = series["id"]
    ep = (await client.post(f"/api/v1/series/{sid}/episodes",
                            json={"title": "UI", "target_duration_s": 9})).json()["id"]
    page = (await client.get(f"/episodes/{ep}/storyboard")).text
    assert "Кадри відкриваються після затвердження" in page and "Збірка відкривається" in page

    await client.post(f"/api/v1/episodes/{ep}/script/versions", json={"text_md": "Сцена"})
    await _approve(client, ep, "world", "script")
    await client.post(f"/api/v1/episodes/{ep}/shots/generate")
    await _approve(client, ep, "shotlist", "voice", "assets")

    r = await client.post(f"/episodes/{ep}/storyboard/frames", data={"variants": "2"})
    assert "Кадри сторіборду" in r.text and "готово" in r.text
    frames = (await client.get(f"/api/v1/episodes/{ep}/frames")).json()
    r = await client.post(f"/frames/{frames[0]['id']}/edit", data={"instruction": "прибери чашку"})
    assert "Правка кадру" in r.text and "готово" in r.text
    assert "Опишіть правку" in (await client.post(f"/frames/{frames[0]['id']}/edit",
                                                  data={"instruction": ""})).text
    page = (await client.get(f"/episodes/{ep}/storyboard")).text
    assert "правка: «прибери чашку»" in page and "✓ обрано" in page

    r = await client.post(f"/episodes/{ep}/music", files={"file": ("m.wav", tone_wav(0.5))})
    assert r.headers["HX-Refresh"] == "true"
    await _approve(client, ep, "storyboard")
    r = await client.post(f"/episodes/{ep}/animatic/approve")
    assert "зберіть аніматик" in r.text
    r = await client.post(f"/episodes/{ep}/animatic/render")
    assert "Збірка аніматика" in r.text and "готово" in r.text
    page = (await client.get(f"/episodes/{ep}/storyboard")).text
    assert "<video" in page and "Затвердити аніматик" in page and "m.wav" in page
    r = await client.post(f"/episodes/{ep}/animatic/approve")
    assert r.headers["HX-Refresh"] == "true"
    assert "Генерація руху» відкрито" in (await client.get(f"/episodes/{ep}/storyboard")).text


# --- Spec 010: бюджет, налаштування, ліцензії ----------------------------------------------

async def test_budget_page_and_limits(client, episode):
    page = (await client.get("/budget")).text
    assert "Бюджет за" in page and "вартість готової хвилини" in page
    assert 'href="/budget"' in page and 'href="/settings"' in page
    r = await client.post("/budget/limits",
                          data={"monthly_limit_usd": "55,5", "episode_limit_usd": "12"})
    assert r.headers["HX-Refresh"] == "true"
    s = (await client.get("/api/v1/budget")).json()
    assert (s["monthly_limit_usd"], s["episode_limit_usd"]) == (55.5, 12.0)
    assert (await client.post("/budget/limits", data={"monthly_limit_usd": "x",
                                                      "episode_limit_usd": "1"})).status_code == 422
    assert (await client.get("/budget", params={"month": "2020-01"})).status_code == 200


async def test_needs_confirmation_in_ui(client, series, monkeypatch):
    from app import budget

    async def pricey(*a, **k):
        return 100.0
    monkeypatch.setattr(budget, "estimate_job", pricey)
    c = (await client.post(f"/api/v1/series/{series['id']}/characters",
                           json={"name": "Їжачок"})).json()
    r = await client.post(f"/characters/{c['id']}/portrait", data={"variants": "1"})
    assert "потрібне підтвердження витрат" in r.text and "Прогноз $100.00" in r.text
    assert "Підтвердити витрату" in (await client.get("/budget")).text
    job = (await client.get("/api/v1/jobs", params={"status": "needs_confirmation"})).json()[0]
    r = await client.post(f"/jobs/{job['id']}/confirm")
    assert "готово" in r.text
    r = await client.post(f"/jobs/{job['id']}/cancel")
    assert "не очікує підтвердження" in r.text


async def test_settings_page_and_account_edit(client):
    page = (await client.get("/settings")).text
    assert "ElevenLabs" in page and "MiniMax H3" in page and "лише тестовий" in page
    acc = next(a for a in (await client.get("/api/v1/provider-accounts")).json()
               if a["provider"] == "elevenlabs")
    r = await client.post(f"/provider-accounts/{acc['id']}",
                          data={"plan": "starter", "commercial_ok": "1",
                                "territory_restrictions": "eu; us", "notes": "оплачено"})
    assert r.headers["HX-Refresh"] == "true"
    acc = next(a for a in (await client.get("/api/v1/provider-accounts")).json()
               if a["provider"] == "elevenlabs")
    assert acc["plan"] == "starter" and acc["commercial_ok"]
    assert acc["territory_restrictions"] == ["EU", "US"]


async def test_episode_ledger_page(client, episode):
    page = (await client.get(f"/episodes/{episode['id']}/ledger")).text
    assert "Ліцензійна перевірка" in page and "provenance.csv" in page
    assert "Бюджет і ліцензії" in page


# --- Spec 006: генерація руху ----------------------------------------------------------------

async def test_generation_page_flow(client, series):
    from test_api_generation import build

    data = await build(client, series, animatic_approved=False)
    ep = data["ep"]
    page = (await client.get(f"/episodes/{ep}/generation")).text
    assert "відкривається лише після затвердження аніматика" in page
    await _approve(client, ep, "animatic")

    page = (await client.get(f"/episodes/{ep}/generation")).text
    assert "Тест трьох шотів" in page and "прогноз одного проходу" in page
    assert "Оберіть 1–3 моделі" in (await client.post(f"/episodes/{ep}/generation/test")).text
    r = await client.post(f"/episodes/{ep}/generation/test", data={"models": ["fake"]})
    assert "Генерація руху" in r.text and "готово" in r.text and "дублів 3/3" in r.text

    r = await client.post(f"/episodes/{ep}/generation/run", data={"takes": "1", "seed": "5"})
    assert "готово" in r.text and "витрачено $" in r.text
    page = (await client.get(f"/episodes/{ep}/generation")).text
    assert page.count("/api/v1/takes/") >= 6 and "✓ обрано" in page and "🔁 Ще дубль" in page


async def test_assembly_page_flow(client, series):  # spec 007, T7
    from app.assembly.render import default_lut
    from app.voice.audio import tone_wav
    from test_api_assembly import select_all
    from test_api_generation import build

    data = await build(client, series)
    ep, b = data["ep"], data["shots"]["B"]
    page = (await client.get(f"/episodes/{ep}/assembly")).text
    assert "🔒 Монтаж відкривається" in page and "✂️ Монтаж" in page
    await select_all(client, ep)
    await _approve(client, ep, "generation")

    page = (await client.get(f"/episodes/{ep}/assembly")).text
    assert "Фінальний рендер" in page and b["code"] in page and "Постобробка дублів" in page
    r = await client.post(f"/episodes/{ep}/assembly/clip/{b['id']}", data={"in_s": "2", "out_s": "1"})
    assert "пізніше за початок" in r.text
    r = await client.post(f"/episodes/{ep}/assembly/clip/{b['id']}",
                          data={"in_s": "0,4", "out_s": "2"})
    assert r.headers.get("HX-Refresh") == "true"
    r = await client.post(f"/episodes/{ep}/assembly/clip/{b['id']}/move", data={"direction": "up"})
    assert r.headers.get("HX-Refresh") == "true"
    assert "кількома словами" in (await client.post(f"/episodes/{ep}/assembly/music/generate",
                                                    data={"prompt": "x"})).text
    r = await client.post(f"/episodes/{ep}/assembly/music/generate",
                          data={"prompt": "весела флейта", "instrumental": "1"})
    assert "Генерація музики" in r.text and "готово" in r.text
    r = await client.post(f"/episodes/{ep}/assembly/sfx/{b['id']}/upload",
                          files={"file": ("step.wav", tone_wav(0.5), "audio/wav")})
    assert r.headers.get("HX-Refresh") == "true"
    r = await client.post(f"/episodes/{ep}/assembly/post",
                          data={"upscale": "", "interpolate": "", "deflicker": "1"})
    assert "Постобробка дублів" in r.text and "готово" in r.text
    r = await client.post(f"/episodes/{ep}/assembly/settings", data={"grain": "8", "lut": "1"})
    assert r.headers.get("HX-Refresh") == "true"
    r = await client.post(f"/episodes/{ep}/assembly/render")
    assert "Фінальний рендер" in r.text and "готово" in r.text
    r = await client.post(f"/episodes/{ep}/assembly/export")
    assert "Експорт у DaVinci Resolve" in r.text and "готово" in r.text
    page = (await client.get(f"/episodes/{ep}/assembly")).text
    assert "Затвердити монтаж" in page and "Пакет для Resolve" in page and "step.wav" in page
    r = await client.post(f"/episodes/{ep}/assembly/approve")
    assert r.headers.get("HX-Refresh") == "true"

    sid = series["id"]
    r = await client.post(f"/series/{sid}/templates/lut",
                          files={"file": ("warm.cube", default_lut(3).encode(), "text/plain")})
    assert r.headers.get("HX-Refresh") == "true"
    r = await client.post(f"/series/{sid}/templates/endcard",
                          files={"file": ("x.txt", b"x", "text/plain")})
    assert "Підтримуються" in r.text
    page = (await client.get(f"/series/{sid}")).text
    assert "Шаблони серіалу" in page and "warm.cube" in page
    assert (await client.post(f"/series/{sid}/templates/lut/delete")).headers.get("HX-Refresh")


async def test_shorts_page_flow(client, series, monkeypatch):  # spec 008, T6
    from app.config import get_settings
    from test_api_shorts import assembled

    monkeypatch.setenv("SHORTS_MIN_S", "2")
    get_settings.cache_clear()
    data = await assembled(client, series)
    ep, c = data["ep"], data["shots"]["C"]
    page = (await client.get(f"/episodes/{ep}/shorts")).text
    assert "🔒 Shorts відкриваються" in page and "📱 Shorts" in page
    await _approve(client, ep, "assembly")

    r = await client.post(f"/shots/{c['id']}/favorite", data={"favorite": "1"})
    assert r.headers.get("HX-Refresh") == "true"
    r = await client.post(f"/episodes/{ep}/shorts/suggest")
    assert r.headers.get("HX-Refresh") == "true"
    page = (await client.get(f"/episodes/{ep}/shorts")).text
    assert "★ " + c["code"] in page and "✨ пропозиція" in page and "Повна серія на каналі" in page
    shorts = (await client.get(f"/api/v1/episodes/{ep}/shorts")).json()["shorts"]
    sid = shorts[0]["id"]
    assert "пізніше" in (await client.post(f"/shorts/{sid}/edit",
                                           data={"start_s": "3", "end_s": "1"})).text
    r = await client.post(f"/shorts/{sid}/edit", data={
        "title": "Ранок", "start_s": "0", "end_s": "4", "subtitles": "1",
        "endcard_text": "Повна серія на каналі", "endcard_s": "2", "related_video": "",
        "t": ["0", "3"], "x": ["20", "80,5"]})
    assert r.headers.get("HX-Refresh") == "true"
    s = (await client.get(f"/api/v1/episodes/{ep}/shorts")).json()["shorts"]
    assert next(x for x in s if x["id"] == sid)["crop"] == [{"t": 0.0, "x": 0.2},
                                                           {"t": 3.0, "x": 0.805}]
    r = await client.post(f"/shorts/{sid}/render")
    assert "Рендер Short" in r.text and "готово" in r.text
    page = (await client.get(f"/episodes/{ep}/shorts")).text
    assert "відрендерено" in page and "Затвердити Shorts" in page
    r = await client.post(f"/episodes/{ep}/shorts/new", data={"start_s": "0", "end_s": "999"})
    assert "за межі" in r.text
    r = await client.post(f"/series/{series['id']}/subtitle-style",
                          data={"color": "#FFEE00", "size": "90", "bold": "1"})
    assert r.headers.get("HX-Refresh") == "true"
    assert "#FFEE00" in (await client.get(f"/series/{series['id']}")).text
    assert "застарів" in (await client.get(f"/episodes/{ep}/shorts")).text  # стиль змінився
    get_settings.cache_clear()


async def test_publish_page_flow(client, series):  # spec 009, T6
    from test_api_publish import future
    from test_api_shorts import assembled
    from test_licensing import make_all_real

    data = await assembled(client, series)
    ep = data["ep"]
    page = (await client.get(f"/episodes/{ep}/publish")).text
    assert "🚀 Публікація" in page and "🔒 Публікація відкривається" in page
    await _approve(client, ep, "assembly")
    settings = (await client.get("/settings")).text
    assert "Підключити тестовий канал" in settings
    r = await client.get("/publish/youtube/connect")
    await client.get(r.headers["location"].replace("http://localhost:8000", ""))
    assert "Тестовий канал (Fake)" in (await client.get("/settings")).text

    r = await client.post(f"/episodes/{ep}/publish/new")
    assert r.headers.get("HX-Refresh") == "true"
    page = (await client.get(f"/episodes/{ep}/publish")).text
    assert "Створено для дітей?" in page and "fieldset class=\"choice missing\"" in page
    assert "⛔ Ліцензія" in page
    pub = (await client.get(f"/api/v1/episodes/{ep}/publications")).json()[0]
    r = await client.post(f"/publications/{pub['id']}/suggest")
    assert "Метадані для YouTube" in r.text and "готово" in r.text
    r = await client.post(f"/publications/{pub['id']}/publish")
    assert "Публікацію заблоковано" in r.text and "Ліцензія" in r.text
    await make_all_real()
    r = await client.post(f"/publications/{pub['id']}/edit", data={
        "title": "Ранок Їжачка", "description": "Опис", "tags": "казка, для дітей",
        "made_for_kids": "yes", "synthetic": "no", "privacy": "private",
        "publish_at": future(), "playlist_id": "PLfake-main"})
    assert r.headers.get("HX-Refresh") == "true"
    opts = (await client.get("/publish/playlists-options", params={"selected": "PLfake-main"})).text
    assert 'value="PLfake-main" selected' in opts
    r = await client.post(f"/publications/{pub['id']}/thumb-frame", data={"at_s": "1"})
    assert r.headers.get("HX-Refresh") == "true"
    page = (await client.get(f"/episodes/{ep}/publish")).text
    assert "Усі перевірки пройдено" in page
    r = await client.post(f"/publications/{pub['id']}/publish")
    assert "Завантаження на YouTube" in r.text and "готово" in r.text
    page = (await client.get(f"/episodes/{ep}/publish")).text
    assert "заплановано" in page and "https://youtu.be/" in page and "Затвердити етап" in page
    r = await client.post(f"/episodes/{ep}/publish/approve")
    assert r.headers.get("HX-Refresh") == "true"
