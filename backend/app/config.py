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
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: str = "high"  # low | medium | high | xhigh | max
    openai_api_key: str = ""
    gemini_api_key: str = ""
    elevenlabs_api_key: str = ""
    elevenlabs_model: str = "eleven_v4"
    elevenlabs_plan: str = "free"  # free → commercial_ok=false (FR-003-04); starter, creator, pro…
    elevenlabs_usd_per_1k_chars: float = 0.20
    elevenlabs_default_voice_id: str = ""
    # Моделі, що розуміють аудіотеги [whispers]…; для решти теги вирізаються
    elevenlabs_tag_models: str = "eleven_v3,eleven_v3_conversational,eleven_v4,eleven_v4_turbo"
    fal_key: str = ""
    fal_image_model: str = "fal-ai/flux-2/klein/4b"  # текст → зображення
    fal_edit_model: str = "fal-ai/nano-banana-pro/edit"  # з референсами героя
    fal_t2i_usd_per_mp: float = 0.005
    fal_edit_usd_per_image: float = 0.15
    fal_video_model: str = "kling-v3-standard"  # kling-v3-standard | kling-v3-pro | seedance-2 | wan-2.2
    # Spec 007 — ⚠️ ціни fal на сторінках API не вказані: консервативні оцінки, уточніть у кабінеті
    fal_music_usd_per_s: float = 0.0005  # ACE-Step (PROVIDERS.md: ≈ $1 за 83 хв)
    fal_sfx_usd_per_s: float = 0.002  # MMAudio v2
    fal_upscale_usd_per_s: float = 0.05  # SeedVR2 video → 1080p
    fal_interpolate_usd_per_s: float = 0.01  # RIFE
    comfyui_url: str = ""
    # Spec 008: тривалість Shorts (FR-008-04). YouTube приймає до 180 с (⚠️ перевіряйте правила)
    shorts_min_s: float = 15.0
    shorts_max_s: float = 60.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
