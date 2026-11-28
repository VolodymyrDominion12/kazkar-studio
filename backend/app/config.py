from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://kazkar:kazkar@localhost:5432/kazkar"
    redis_url: str = "redis://localhost:6379/0"

    s3_endpoint: str = "http://localhost:9000"
    s3_access_key: str = "kazkar"
    s3_secret_key: str = "kazkar-secret"
    s3_bucket: str = "kazkar-media"

    monthly_budget_usd: float = 40.0
    episode_budget_usd: float = 15.0

    anthropic_api_key: str = ""
    openai_api_key: str = ""
    gemini_api_key: str = ""
    elevenlabs_api_key: str = ""
    fal_key: str = ""
    comfyui_url: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
