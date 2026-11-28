# 009 — Технічний план

## Відповідність конституції
- [x] Ст. 3 — новий інтерфейс `PublishProvider` (`providers/base.py`): `auth_url`, `exchange_code`, `channel`, `playlists`, `upload` (resumable), `set_thumbnail`, `add_to_playlist`, `video_status`. Адаптер `YouTubePublisher` — сирий HTTP (httpx) до YouTube Data API v3, без Google SDK; `FakePublisher` — канал у пам'яті для тестів і роботи офлайн.
- [x] Ст. 4 — обкладинка (кадр серії / згенерована / завантажена) → `Asset` + `Provenance` + `CostEntry`. Метадані від LLM → `CostEntry` через задачу.
- [x] Ст. 5 — публікацію можна запустити лише коли етап «Публікація» може початися (затверджено всі обов'язкові етапи, тобто монтаж); Short — лише свіжий відрендерений.
- [x] Ст. 6 / FR-009-04 — перед завантаженням `license_check`; помилки → відмова з переліком причин. Обкладинка входить у корені ліцензійної перевірки.
- [x] Ст. 7 — LLM-метадані (`publish.suggest`) і завантаження (`publish.upload`) — `Job`.
- [x] Ст. 8 — OAuth client id/secret — у `.env` (або JSON-файл Google через `YOUTUBE_CLIENT_SECRETS_FILE`); refresh-токен — у файлі `YOUTUBE_TOKEN_FILE` (том `secrets` у Docker), у БД лише шлях до нього.

## Факти API (перевірено в документації developers.google.com, 28.11.2026)
| Що | Значення |
|---|---|
| Завантаження | `POST https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status` → `Location` (URI сесії) → `PUT` шматками кратними 256 КБ з `Content-Range`; `308` + `Range` — продовжити; `201` — готово. Статус сесії: `PUT` з `Content-Range: bytes */TOTAL`. `404` — сесія прострочена, починати знову. |
| Поля | `status.selfDeclaredMadeForKids`, `status.containsSyntheticMedia` (задаються при insert), `status.privacyStatus` (private/unlisted/public; без значення — public!), `status.publishAt` (ISO 8601, лише з `private`). |
| Обкладинка | `POST https://www.googleapis.com/upload/youtube/v3/thumbnails/set?videoId=…` (JPEG/PNG); для Shorts — лише після `processingDetails.processingStatus = succeeded`. |
| Плейлист | `POST /youtube/v3/playlistItems?part=snippet`, `snippet.playlistId` + `snippet.resourceId {kind: youtube#video, videoId}`. |
| Статус | `GET /youtube/v3/videos?part=status,processingDetails&id=…` (`processingDetails` бачить лише власник). |
| Квоти | Окремий ліміт: 100 викликів `videos.insert` на день (по 1). Решта — 10 000 одиниць на день: `thumbnails.set` ≈ 50, `playlistItems.insert` 50, `videos.list`/`playlists.list` 1. Скидання — опівночі за тихоокеанським часом. |
| OAuth | `https://accounts.google.com/o/oauth2/v2/auth` (`access_type=offline`, `prompt=consent`), токени — `https://oauth2.googleapis.com/token`. Скоупи: `youtube.upload` + `youtube` (плейлисти, обкладинки). |
| relatedVideo | ⚠️ Поля «пов'язане відео» для Shorts в API немає → посилання на повну серію додається в опис Short; у Studio його можна поставити вручну. |

## Рішення
| Питання | Рішення |
|---|---|
| Підключення (US-009-01) | `/publish/youtube/connect` → згода Google → `/publish/youtube/callback` (перевірка `state`) → токени у файл, канал (id, назва) у `publish_accounts`. Fake-провайдер, коли немає ключів, «підключає» тестовий канал без мережі. |
| Чернетка публікації | `Publication`: серія або Short; назва, опис, теги, мова, категорія, «для дітей» (`None`, доки автор не обрав — FR-009-02), синтетика (`None` + підказка — FR-009-03), приватність, `publish_at`, плейлист, обкладинка; статус `draft → uploading → processing → scheduled / published / private`, `failed`. |
| Метадані (US-009-02) | LLM (структурована відповідь) → назва ≤ 100 символів, опис, теги ≤ 500 символів разом (⚠️ ліміти YouTube з пам'яті). Таймкоди — не від LLM, а з таймлайна: старт кожної сцени; додаються, лише якщо ≥ 3 розділи по ≥ 10 с, перший 0:00 (⚠️ правила розділів YouTube). Опис Short отримує «Повна серія: https://youtu.be/…», коли серію вже завантажено. |
| Обкладинка (US-009-03) | Кадр фінального рендера в момент t (1280×720 / 720×1280, JPEG) · згенерована `ImageProvider` з референсами героїв · власний файл ≤ 2 МБ. |
| Розклад (FR-009-05) | Час у формі — `Europe/Kyiv` (налаштування `PUBLISH_TIMEZONE`), зберігається в UTC; `publishAt` лише в майбутньому (≥ 15 хв) і з `private`. |
| Квота (FR-009-06) | Таблиця `api_quota`: кожен виклик → (день за тихоокеанським часом, метод, одиниці). Перед завантаженням — перевірка обох лімітів (`YOUTUBE_UPLOADS_PER_DAY=100`, `YOUTUBE_QUOTA_PER_DAY=10000`); на сторінці — лічильник за сьогодні. |
| Обробка після завантаження | Задача опитує `videos.list` до завершення обробки (кожні 15 с, до 15 хв), потім ставить обкладинку й додає в плейлист. Кнопка «Оновити статус» — одне опитування (1 одиниця). |
| Повторне завантаження | URI resumable-сесії зберігається; повтор задачі продовжує з останнього підтвердженого байта. |
| Шлюз PUBLISH | Ліцензійна перевірка + хоча б одна публікація серії зі статусом «заплановано» або «опубліковано». |
| Посилання для Shorts (FR-008-03) | Коли серію завантажено → `Short.related_video` = `https://youtu.be/{id}` для всіх Shorts цієї серії, у яких поле порожнє. |

## Компоненти та файли
| Файл | Зміна |
|------|-------|
| `models.py` + міграція 0010 | `PublishAccount`, `Publication`, `ApiQuota` |
| `providers/base.py`, `youtube.py`, `fake.py`, `registry.py` | `PublishProvider` |
| `publishing/meta.py` | чисте: таймкоди, ліміти полів, підказка синтетики, опис Short |
| `publishing/service.py` | токени, квота, перевірки, задачі `publish.suggest` / `publish.upload` |
| `api/publish.py`, `templates/publish.html`, `settings.html` | REST, сторінка «Публікація», підключення каналу |
| `api/series.py` | шлюз PUBLISH |

## Тестова стратегія
Адаптер YouTube — `httpx.MockTransport`: OAuth, resumable (308 → 201), продовження перерваної сесії, оновлення токена, обкладинка, плейлист, статус. Чисті функції метаданих. API — Fake-провайдер: підключення, LLM-метадані, обов'язковий вибір «для дітей», ліцензійне блокування з причинами, квота, розклад, статуси, обкладинки, посилання Short ← серія, шлюз.
