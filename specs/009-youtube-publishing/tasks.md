# 009 — Задачі

- [x] T1 — Моделі `PublishAccount`, `Publication`, `ApiQuota` + міграція 0010
- [x] T2 — `PublishProvider`: YouTube (OAuth, resumable, обкладинка, плейлист, статус) + Fake — `pytest tests/test_youtube.py`
- [x] T3 — Метадані: таймкоди, ліміти, підказка синтетики (FR-009-03) — `pytest tests/test_publish_meta.py`
- [x] T4 — Сервіс: токени (ст. 8), квота (FR-009-06), перевірки (FR-009-02, FR-009-04), задачі `publish.suggest` і `publish.upload`, розклад (FR-009-05), шлюз PUBLISH
- [x] T5 — REST (US-009-01..04) — `pytest tests/test_api_publish.py`
- [x] T6 — UI: сторінка «Публікація», підключення каналу в налаштуваннях; Docker-том для токена
