"""Локальна постобробка FFmpeg (FR-007-02) — працює без ключів і без витрат.

Апскейл lanczos замість Video2X/SeedVR2 і змішування кадрів замість RIFE: якість нижча, але
результат — справжній похідний файл (provider="ffmpeg", license="derived").
"""

import asyncio

from app.assembly import render
from app.providers.base import ProviderResult


def _result(data: bytes, model: str, **params) -> ProviderResult:
    return ProviderResult(data=data, mime="video/mp4", provider="ffmpeg", model=model,
                          license="derived", commercial_ok=True, params=params)


class LocalUpscale:
    name = "ffmpeg"

    def estimate_cost(self, duration_s: float) -> float:
        return 0.0

    async def upscale(self, video: bytes, scale: int = 2, **opts) -> ProviderResult:
        aspect = opts.get("aspect", "16:9")
        data = await asyncio.to_thread(render.upscale_lanczos, video, aspect)
        return _result(data, "lanczos-1080p", aspect=aspect)


class LocalInterpolate:
    name = "ffmpeg"

    def estimate_cost(self, duration_s: float) -> float:
        return 0.0

    async def interpolate(self, video: bytes, factor: int = 2, **opts) -> ProviderResult:
        data = await asyncio.to_thread(render.interpolate_blend, video, factor)
        return _result(data, "framerate-blend", factor=factor)
