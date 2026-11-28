"""Реєстр провайдерів: обирає реальний адаптер, якщо є ключ, інакше Fake.

Додати новий сервіс = написати клас-адаптер і рядок у _REGISTRY. Решту коду міняти не треба.
"""

from app.config import get_settings
from app.providers import fake

_REGISTRY: dict[str, dict[str, type]] = {
    "llm": {"fake": fake.FakeLLM},          # TODO spec 002: "anthropic", "openai", "gemini"
    "tts": {"fake": fake.FakeTTS},          # TODO spec 003: "elevenlabs", "respeecher", "upload"
    "image": {"fake": fake.FakeImage},      # TODO spec 004: "gemini", "fal_flux_klein", "comfyui"
    "video": {"fake": fake.FakeVideo},      # TODO spec 006: "fal_kling", "fal_seedance", "veo", "comfyui_wan22"
}

_KEY_FOR = {
    "anthropic": "anthropic_api_key",
    "openai": "openai_api_key",
    "gemini": "gemini_api_key",
    "elevenlabs": "elevenlabs_api_key",
    "fal_kling": "fal_key",
    "fal_seedance": "fal_key",
    "fal_flux_klein": "fal_key",
    "comfyui": "comfyui_url",
    "comfyui_wan22": "comfyui_url",
}


def available(kind: str) -> list[str]:
    s = get_settings()
    return [
        name for name in _REGISTRY.get(kind, {})
        if name == "fake" or getattr(s, _KEY_FOR.get(name, ""), "")
    ]


def get(kind: str, name: str | None = None):
    names = available(kind)
    chosen = name if name in names else next((n for n in names if n != "fake"), "fake")
    return _REGISTRY[kind][chosen]()
