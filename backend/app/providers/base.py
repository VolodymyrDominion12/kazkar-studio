"""Інтерфейси провайдерів (Конституція, ст. 3).

Домен знає тільки ці протоколи. Конкретні компанії (ElevenLabs, fal.ai, Kling, ComfyUI...)
реалізуються окремими адаптерами в цьому пакеті й реєструються в registry.py.
"""

from dataclasses import dataclass, field
from typing import Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


@dataclass
class ProviderResult:
    """Кожен виклик повертає файл + дані для журналу й бюджету (FR-010-01)."""

    data: bytes | None = None
    url: str | None = None
    mime: str = "application/octet-stream"
    cost_usd: float = 0.0
    provider: str = ""
    model: str = ""
    seed: int | None = None
    params: dict = field(default_factory=dict)
    license: str = "unknown"
    commercial_ok: bool = False
    duration_s: float | None = None


@dataclass
class LLMResult[V]:
    """Відповідь LLM + дані для бюджету (Конституція ст. 4)."""

    value: V
    provider: str = ""
    model: str = ""
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0


class LLMError(Exception):
    """LLM не дала придатної відповіді (відмова, обрізаний вихід, мережа)."""


class LLMProvider(Protocol):
    name: str

    async def complete(self, system: str, prompt: str) -> LLMResult[str]: ...

    async def structured(self, system: str, prompt: str, schema: type[T]) -> LLMResult[T]: ...


class TTSProvider(Protocol):
    name: str

    async def synthesize(self, text: str, voice_id: str, **opts) -> ProviderResult: ...


class ImageProvider(Protocol):
    name: str

    async def generate(
        self, prompt: str, refs: list[bytes] | None = None, aspect: str = "16:9", **opts
    ) -> ProviderResult: ...


class VideoProvider(Protocol):
    name: str

    async def image_to_video(
        self,
        frame: bytes,
        prompt: str,
        duration_s: float,
        last_frame: bytes | None = None,
        native_audio: bool = False,  # FR-006-02: за замовчуванням вимкнено
        **opts,
    ) -> ProviderResult: ...

    def estimate_cost(self, duration_s: float, resolution: str = "720p",
                      model: str | None = None, native_audio: bool = False) -> float: ...


class LipSyncProvider(Protocol):
    name: str

    async def lipsync(self, image_or_video: bytes, audio: bytes, **opts) -> ProviderResult: ...

    def estimate_cost(self, audio_s: float) -> float: ...


class MusicProvider(Protocol):
    """US-007-02: музика за промптом (ACE-Step)."""

    name: str

    async def music(self, prompt: str, duration_s: float, **opts) -> ProviderResult: ...

    def estimate_cost(self, duration_s: float) -> float: ...


class SfxProvider(Protocol):
    """US-007-02: фолі-звуки з відео (MMAudio). Повертає аудіо (WAV)."""

    name: str

    async def foley(self, video: bytes, prompt: str, duration_s: float,
                    **opts) -> ProviderResult: ...

    def estimate_cost(self, duration_s: float) -> float: ...


class UpscaleProvider(Protocol):
    """FR-007-02, крок 1: апскейл до 1080p (SeedVR2 / Video2X)."""

    name: str

    async def upscale(self, video: bytes, scale: int = 2, **opts) -> ProviderResult: ...

    def estimate_cost(self, duration_s: float) -> float: ...


class InterpolateProvider(Protocol):
    """FR-007-02, крок 2: інтерполяція кадрів (RIFE)."""

    name: str

    async def interpolate(self, video: bytes, factor: int = 2, **opts) -> ProviderResult: ...

    def estimate_cost(self, duration_s: float) -> float: ...
