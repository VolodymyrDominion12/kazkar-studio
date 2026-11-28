# 🦔 Казкар Студія (Kazkar Studio)

Єдиний інтерфейс для створення дитячих мультфільмів за допомогою ШІ:
**сценарій → озвучка → персонажі → сторіборд → аніматик → генерація шотів → монтаж → серія + Shorts → YouTube**.

Стек: Python 3.12 · FastAPI · PostgreSQL · Redis + Celery · MinIO · FFmpeg · Docker · Jinja2 + HTMX.
Методологія: **Spec Driven Development**.

## З чого почати читати
1. [`docs/CONCEPT.md`](docs/CONCEPT.md) — концепція: процес, екрани, архітектура, дорожня карта.
2. [`docs/PROVIDERS.md`](docs/PROVIDERS.md) — які сервіси підключаємо, їхні ціни та ліцензії.
3. [`specs/constitution.md`](specs/constitution.md) — незмінні правила проєкту.
4. [`specs/`](specs/) — специфікації функцій 001–010.

## Запуск (потрібен Docker)
```bash
cp .env.example .env
docker compose up --build
```
- Інтерфейс: http://localhost:8000
- API-документація (Swagger): http://localhost:8000/docs
- Консоль сховища MinIO: http://localhost:9001 (kazkar / kazkar-secret)

Без жодних API-ключів усе працює на **Fake-провайдерах**, без витрат. Ключі додаються в `.env` поступово.

## Як працювати за Spec Driven Development
```
1. Обираєш специфікацію (specs/NNN-*/spec.md) → доводиш до статусу Approved
2. Пишеш plan.md (як реалізувати) за шаблоном specs/_template/
3. Розбиваєш на tasks.md (маленькі задачі з посиланнями на FR)
4. Код + тест на кожну FR → позначаєш задачу [x]
```
Зручно робити це разом із Claude Code: «Реалізуй задачу T5 зі specs/001-projects-and-pipeline/tasks.md відповідно до конституції».

## Структура
```
kazkar-studio/
├── docs/            концепція, сервіси
├── specs/           конституція, шаблони, специфікації 001–010
├── backend/app/
│   ├── api/         REST + сторінки UI
│   ├── pipeline/    машина етапів і шлюзи
│   ├── providers/   інтерфейси та адаптери сервісів ШІ
│   ├── worker/      Celery-задачі (генерація, FFmpeg, YouTube)
│   ├── templates/   HTML (Jinja2 + HTMX)
│   ├── models.py    таблиці БД
│   └── main.py
├── tests/
├── docker-compose.yml · Dockerfile · pyproject.toml · Makefile
```

## Поточний стан
✅ MVP-0 (скелет, specs/001 T1–T9): серіали, серії, персонажі, локації, етапи зі шлюзами,
сторінки «Біблія серіалу» й канбан серії, міграції Alembic, сховище MinIO, Fake-провайдери, тести.
➡️ Далі: MVP-1 (специфікації 002–005, 010): перший аніматик.

## Розробка без Docker
```bash
uv venv -p 3.12 .venv && uv pip install -p .venv -e '.[dev]'
.venv/bin/pytest -q          # тести на SQLite + локальний S3 (moto), Postgres не потрібен
.venv/bin/ruff check backend tests
```
Нова міграція після зміни `models.py`: `make migration m="опис"` (або `alembic revision --autogenerate` у `backend/`).
