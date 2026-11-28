"""fal.ai для spec 007: музика (ACE-Step), фолі (MMAudio v2), апскейл (SeedVR2), інтерполяція (RIFE).

Поля — з документації API fal (листопад 2026). ⚠️ Ціни на сторінках API не вказані — беремо
оцінки з налаштувань (`FAL_*_USD_PER_S`). ⚠️ Ваги MMAudio — CC BY-NC 4.0 (картка моделі на
Hugging Face): такий звук позначається `commercial_ok=false` і блокує публікацію (ст. 6).
"""

import asyncio

from app.config import get_settings
from app.providers.base import ProviderResult
from app.providers.fal_common import FalError, FalSession

MUSIC_ENDPOINT = "fal-ai/ace-step/prompt-to-audio"
SFX_ENDPOINT = "fal-ai/mmaudio-v2"
UPSCALE_ENDPOINT = "fal-ai/seedvr/upscale/video"
INTERPOLATE_ENDPOINT = "fal-ai/rife/video"
MAX_MUSIC_S = 240.0


class PostError(Exception):
    pass


async def _duration(video: bytes) -> float:
    from app.assembly.render import media_info

    return (await asyncio.to_thread(media_info, video))["duration_s"]


class _FalBase:
    name = "fal"
    price_setting = ""

    def __init__(self, session: FalSession | None = None):
        self.session = session or FalSession()

    def estimate_cost(self, duration_s: float) -> float:
        return round(max(duration_s, 0.0) * getattr(get_settings(), self.price_setting), 4)

    async def _call(self, endpoint: str, body: dict, field: str) -> tuple[dict, bytes, str]:
        try:
            out = await self.session.run(endpoint, body)
            file = out.get(field) or {}
            if not file.get("url"):
                raise PostError(f"{endpoint}: fal.ai не повернув файл")
            data = await self.session.download(file["url"])
        except FalError as e:
            raise PostError(str(e)) from e
        return out, data, file.get("content_type") or ""

    async def _upload_video(self, video: bytes) -> str:
        try:
            return await self.session.upload(video, "video/mp4", "clip.mp4")
        except FalError as e:
            raise PostError(str(e)) from e


class FalMusic(_FalBase):
    price_setting = "fal_music_usd_per_s"

    async def music(self, prompt: str, duration_s: float, **opts) -> ProviderResult:
        duration = round(min(max(duration_s, 5.0), MAX_MUSIC_S), 1)
        body = {"prompt": prompt, "duration": duration,
                "instrumental": bool(opts.get("instrumental", True))}
        if opts.get("seed") is not None:
            body["seed"] = int(opts["seed"])
        out, data, mime = await self._call(MUSIC_ENDPOINT, body, "audio")
        return ProviderResult(
            data=data, mime=mime or "audio/wav", provider=self.name, model=MUSIC_ENDPOINT,
            seed=out.get("seed"), cost_usd=self.estimate_cost(duration), duration_s=duration,
            license="apache-2.0", commercial_ok=True,  # код ACE-Step — Apache 2.0
            params={"prompt": prompt, "instrumental": body["instrumental"],
                    "tags": out.get("tags", "")})


class FalSfx(_FalBase):
    price_setting = "fal_sfx_usd_per_s"

    async def foley(self, video: bytes, prompt: str, duration_s: float,
                    **opts) -> ProviderResult:
        from app.assembly.render import extract_audio

        body = {"video_url": await self._upload_video(video), "prompt": prompt,
                "duration": round(max(duration_s, 1.0), 2)}
        if opts.get("negative_prompt"):
            body["negative_prompt"] = opts["negative_prompt"]
        if opts.get("seed") is not None:
            body["seed"] = int(opts["seed"])
        out, data, _ = await self._call(SFX_ENDPOINT, body, "video")  # відео зі звуком
        wav = await asyncio.to_thread(extract_audio, data)
        return ProviderResult(
            data=wav, mime="audio/wav", provider=self.name, model=SFX_ENDPOINT,
            seed=out.get("seed"), cost_usd=self.estimate_cost(body["duration"]),
            duration_s=body["duration"], license="cc-by-nc-4.0", commercial_ok=False,
            params={"prompt": prompt, "negative_prompt": opts.get("negative_prompt", "")})


class FalUpscale(_FalBase):
    price_setting = "fal_upscale_usd_per_s"

    async def upscale(self, video: bytes, scale: int = 2, **opts) -> ProviderResult:
        duration = await _duration(video)
        body = {"video_url": await self._upload_video(video), "upscale_mode": "target",
                "target_resolution": opts.get("target", "1080p"),
                "output_format": "X264 (.mp4)", "output_quality": "high"}
        out, data, _ = await self._call(UPSCALE_ENDPOINT, body, "video")
        return ProviderResult(
            data=data, mime="video/mp4", provider=self.name, model=UPSCALE_ENDPOINT,
            seed=out.get("seed"), cost_usd=self.estimate_cost(duration), duration_s=duration,
            license="apache-2.0", commercial_ok=True,
            params={"target_resolution": body["target_resolution"]})


class FalInterpolate(_FalBase):
    price_setting = "fal_interpolate_usd_per_s"

    async def interpolate(self, video: bytes, factor: int = 2, **opts) -> ProviderResult:
        duration = await _duration(video)
        body = {"video_url": await self._upload_video(video),
                "num_frames": max(1, int(factor) - 1),  # кадрів між кожною парою
                "use_calculated_fps": True, "use_scene_detection": True}
        _, data, _ = await self._call(INTERPOLATE_ENDPOINT, body, "video")
        return ProviderResult(
            data=data, mime="video/mp4", provider=self.name, model=INTERPOLATE_ENDPOINT,
            cost_usd=self.estimate_cost(duration), duration_s=duration, license="mit",
            commercial_ok=True, params={"factor": factor})
