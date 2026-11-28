from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import (
    assembly,
    assets,
    bible,
    generation,
    ledger,
    publish,
    script,
    series,
    shorts,
    storyboard,
    ui,
    voice,
)
from app.storage import ensure_bucket_on_startup


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Схему БД створює Alembic (`alembic upgrade head`) до старту API, див. docker-compose.yml
    await ensure_bucket_on_startup()
    yield


app = FastAPI(
    title="Kazkar Studio",
    description="Єдиний інтерфейс виробництва дитячих мультфільмів за допомогою ШІ",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(series.router)
app.include_router(bible.router)
app.include_router(script.router)
app.include_router(voice.router)
app.include_router(assets.router)
app.include_router(storyboard.router)
app.include_router(ledger.router)
app.include_router(generation.router)
app.include_router(assembly.router)
app.include_router(shorts.router)
app.include_router(publish.router)
app.include_router(publish.oauth)
app.include_router(ui.router)


@app.get("/health", tags=["system"])
async def health():
    return {"status": "ok"}
