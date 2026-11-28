# 001 — Задачі

- [x] T1 — Машина етапів `app/pipeline/stages.py` (FR-001-02..05) — `pytest tests/test_pipeline_stages.py`
- [x] T2 — Моделі `Series`, `Episode`, `StageStatus`, `Character` (FR-001-01)
- [x] T3 — REST `/api/v1/series`, `/episodes/{id}/stages/*` (FR-001-01, 03)
- [x] T4 — Головна сторінка UI (FR-001-06)
- [x] T5 — Підключити Alembic замість `create_all`, перша міграція — `backend/migrations/`, тести піднімають схему міграціями
- [x] T6 — CRUD для `Character` і `Location` + сторінка «Біблія серіалу» (FR-001-01) — `pytest tests/test_api_bible.py`
- [x] T7 — Сторінка серії з канбаном етапів і кнопками «Затвердити / Повернути» (HTMX) — `pytest tests/test_ui.py`
- [x] T8 — Інтеграційні тести API на SQLite (`aiosqlite`) через `httpx.AsyncClient` — `pytest tests/test_api_series.py`
- [x] T9 — MinIO: створення бакета під час старту, сервіс `storage.put()/get()` — `pytest tests/test_storage.py` (S3-сервер moto)
