"""Реєстр провайдерів: обирає реальний адаптер, якщо є ключ, інакше Fake.

Додати новий сервіс = написати клас-адаптер і рядок у _REGISTRY. Решту коду міняти не треба.
"""

from app.config import get_settings
from app.providers import fake
from app.providers.anthropic_llm import AnthropicLLM
from app.providers.elevenlabs_tts import ElevenLabsTTS
from app.providers.fal_image import FalImage
from app.providers.fal_post import FalInterpolate, FalMusic, FalSfx, FalUpscale
from app.providers.fal_video import FalLipSync, FalVideo
from app.providers.local_post import LocalInterpolate, LocalUpscale

_REGISTRY: dict[str, dict[str, type]] = {
    "llm": {"fake": fake.FakeLLM, "anthropic": AnthropicLLM},  # далі: "openai", "gemini"
    "tts": {"fake": fake.FakeTTS, "elevenlabs": ElevenLabsTTS},  # далі: "respeecher", "piper"
    "image": {"fake": fake.FakeImage, "fal": FalImage},  # далі: "gemini", "comfyui"
    "video": {"fake": fake.FakeVideo, "fal": FalVideo},  # далі: "veo", "comfyui"
    "lipsync": {"fake": fake.FakeLipSync, "fal": FalLipSync},
    "music": {"fake": fake.FakeMusic, "fal": FalMusic},  # spec 007; далі: "elevenlabs"
    "sfx": {"fake": fake.FakeSfx, "fal": FalSfx},
    "upscale": {"ffmpeg": LocalUpscale, "fal": FalUpscale},  # далі: "video2x", "comfyui"
    "interpolate": {"ffmpeg": LocalInterpolate, "fal": FalInterpolate},
}
LOCAL = {"fake", "ffmpeg"}  # працюють без ключів

_KEY_FOR = {
    "anthropic": "anthropic_api_key",
    "openai": "openai_api_key",
    "gemini": "gemini_api_key",
    "elevenlabs": "elevenlabs_api_key",
    "fal_kling": "fal_key",
    "fal_seedance": "fal_key",
    "fal_flux_klein": "fal_key",
    "fal": "fal_key",
    "comfyui": "comfyui_url",
    "comfyui_wan22": "comfyui_url",
}


def available(kind: str) -> list[str]:
    s = get_settings()
    return [
        name for name in _REGISTRY.get(kind, {})
        if name in LOCAL or getattr(s, _KEY_FOR.get(name, ""), "")
    ]


def get(kind: str, name: str | None = None):
    names = available(kind)
    chosen = name if name in names else next((n for n in names if n not in LOCAL), names[0])
    return _REGISTRY[kind][chosen]()


class ProviderUnavailable(Exception):
    pass


def get_strict(kind: str, name: str):
    """Саме цей провайдер — без тихого переходу на Fake (напр., голос, обраний автором)."""
    if name not in _REGISTRY.get(kind, {}):
        raise ProviderUnavailable(f"Невідомий провайдер {kind}: {name}")
    if name not in available(kind):
        env = _KEY_FOR.get(name, "").upper()
        raise ProviderUnavailable(f"Провайдер {name} не налаштовано: додайте {env} у .env")
    return _REGISTRY[kind][name]()
