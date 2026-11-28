# 002 — Технічний план

## Відповідність конституції
- [x] Ст. 3 — LLM лише через `LLMProvider` (`app.providers.base`); адаптер Anthropic живе в `providers/anthropic_llm.py`, домен SDK не імпортує. `FakeLLM` для тестів і офлайну.
- [x] Ст. 4 — кожен LLM-виклик повертає `LLMResult` (значення + `cost_usd`, модель, токени) → `CostEntry` прив'язаний до `Job` і серії. Текстові результати зберігаються в БД (`ScriptVersion`), а не в MinIO.
- [x] Ст. 5 — платної відеогенерації тут немає; гейти етапів перевіряються через `can_start()` (FR-001-05).
- [x] Ст. 7 — генерація сценарію, розбивка на шоти й перевірка віку — це `Job` у Celery; UI опитує стан задачі (HTMX `every 1s`).
- [x] Ст. 8 — ключ `ANTHROPIC_API_KEY` лише з `.env`.

## Рішення
| Питання | Рішення |
|---|---|
| Шлюзи | «Згенерувати сценарій» вимагає `can_start(script)` (затверджений світ). «Розбити на шоти» вимагає `can_start(shotlist)` (затверджений сценарій). |
| Вплив правок на етапи | `touch(stage)`: `not_started → draft`; `approved → reopen()` (наступні етапи йдуть у `review`, FR-001-04). Нова версія сценарію торкається `script`, зміна таблиці — `shotlist`. |
| Хронометраж (AC-002-01) | LLM просимо влучити в ціль; після відповіді `fit_durations()` масштабує тривалості, якщо сума виходить за ±10%, і округлює до 0.5 с (мін. 1 с). |
| Незмінний код (FR-002-04) | `Scene.shot_seq` — лічильник, який лише зростає; код `S{scene:02}_SH{n:02}` видається один раз. Перенумерація змінює тільки `Shot.order`. Повторна розбивка замінює всю таблицю. |
| Гілка (FR-002-05) | є `dialogue` → A; камера не зі «спокійного» набору (locked-off, static, push-in, pull-out, zoom — їх можна зробити паралаксом) → B; інакше → C. Автор може змінити. |
| Попередня вартість | Σ(тривалість A/B × ціна/с відеопровайдера × множник дублів 2.0); гілка C = $0 (без генерації відео). Повна модель бюджету — spec 010. |
| Вікова перевірка (FR-002-06) | `structured()` → `AgeCheckOut(ok, warnings[])`, зберігається у `ScriptVersion.age_check`; лише попередження. |
| Diff (FR-002-03) | `difflib.unified_diff` між двома версіями. |
| Модель LLM | `claude-opus-5-5` (параметр `ANTHROPIC_MODEL`), структуровані відповіді через `messages.parse(output_format=…)`. |

## Компоненти та файли
| Файл | Зміна |
|------|-------|
| `models.py` | + `ScriptVersion`, `Scene`, `ShotCharacter`; `Shot` += `scene_id`, `dialogue`; `Job` += `episode_id`, `result` |
| `migrations/versions/0002_*` | нові таблиці й колонки |
| `providers/base.py` | `LLMResult`; `complete/structured` повертають його |
| `providers/fake.py` | детермінований `FakeLLM` (сценарій, шоти, вікова перевірка) |
| `providers/anthropic_llm.py` | адаптер Claude |
| `script/prompts.py` | системні промпти (FR-002-02) |
| `script/shotlist.py` | чиста логіка: коди, гілки, хронометраж, кошторис |
| `script/service.py` | виконання задач: сценарій, шоти, вікова перевірка |
| `jobs.py` | створення/запуск `Job`, запис `CostEntry` |
| `worker/tasks.py` | Celery-задача `jobs.run` |
| `api/script.py` | REST сценарію, шотів, задач |
| `templates/script.html`, `shots.html`, `_job.html` | UI |

## Тестова стратегія
- Чиста логіка (`shotlist.py`, `prompts.py`, `touch`) — модульні тести.
- API + задачі — інтеграційні на SQLite; у тестах `JobRunner` виконує задачу одразу в процесі замість Celery.
- Адаптер Anthropic — тест із підставним клієнтом (без мережі): перевіряємо параметри запиту й підрахунок вартості.
