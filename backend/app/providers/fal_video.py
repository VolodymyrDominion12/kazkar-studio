"""fal.ai: `VideoProvider` (Kling v3, Seedance 2.0, Wan 2.2) і `LipSyncProvider` (OmniHuman v2).

Поля й ціни — з документації fal (листопад 2026). FR-006-02: нативний звук вимкнено за
замовчуванням. FR-006-05: модель обирається ключем з `VIDEO_MODELS`.
"""

import asyncio
import math
from dataclasses import dataclass

from app.config import get_settings
from app.providers.base import ProviderResult
from app.providers.fal_common import FalError, FalSession
from app.providers.fal_image import image_mime


@dataclass(frozen=True)
class VideoModel:
    key: str
    title: str
    endpoint: str
    image_field: str
    end_field: str | None
    min_s: int
    max_s: int
    usd_per_s: float
    usd_per_s_audio: float
    license: str
    commercial_ok: bool
    supports_seed: bool = False
    frames_mode: bool = False  # Wan: тривалість задається num_frames @ 16 fps
    supports_audio_flag: bool = True


VIDEO_MODELS: dict[str, VideoModel] = {m.key: m for m in [
    VideoModel("kling-v3-standard", "Kling 3 Standard",
               "fal-ai/kling-video/v3/standard/image-to-video", "start_image_url",
               "end_image_url", 3, 15, 0.084, 0.126, "kling-fal-commercial", True),
    VideoModel("kling-v3-pro", "Kling 3 Pro", "fal-ai/kling-video/v3/pro/image-to-video",
               "start_image_url", "end_image_url", 3, 15, 0.112, 0.168,
               "kling-fal-commercial", True),
    VideoModel("seedance-2", "Seedance 2.0 (720p)", "bytedance/seedance-2.0/image-to-video",
               "image_url", "end_image_url", 4, 15, 0.3034, 0.3034,
               "bytedance-fal-commercial", True),
    VideoModel("wan-2.2", "Wan 2.2 A14B (720p)", "fal-ai/wan/v2.2-a14b/image-to-video",
               "image_url", "end_image_url", 2, 10, 0.08, 0.08, "apache-2.0", True,
               supports_seed=True, frames_mode=True, supports_audio_flag=False),
]}
WAN_FPS, WAN_MIN_FRAMES, WAN_MAX_FRAMES = 16, 17, 161

LIPSYNC_ENDPOINT = "bytedance/omnihuman/v2"
LIPSYNC_USD_PER_S = 0.105
LIPSYNC_MIN_AUDIO_S, LIPSYNC_MAX_AUDIO_S = 4.0, 300.0


class VideoError(Exception):
    pass


def billed_duration(model: VideoModel, duration_s: float) -> float:
    """Модель приймає цілі секунди в межах [мін, макс]; Wan — кадри @16 fps."""
    if model.frames_mode:
        frames = min(max(round(duration_s * WAN_FPS) + 1, WAN_MIN_FRAMES), WAN_MAX_FRAMES)
        return round(frames / WAN_FPS, 3)
    return float(min(max(math.ceil(duration_s - 1e-6), model.min_s), model.max_s))


def model_by_key(key: str | None) -> VideoModel:
    key = key or get_settings().fal_video_model
    if key not in VIDEO_MODELS:
        raise VideoError(f"Невідома відеомодель {key}. Доступні: {', '.join(VIDEO_MODELS)}")
    return VIDEO_MODELS[key]


class FalVideo:
    name = "fal"

    def __init__(self, session: FalSession | None = None):
        self.session = session or FalSession()

    def models(self) -> list[VideoModel]:
        return list(VIDEO_MODELS.values())

    def estimate_cost(self, duration_s: float, resolution: str = "720p", model: str | None = None,
                      native_audio: bool = False) -> float:
        m = model_by_key(model)
        price = m.usd_per_s_audio if native_audio else m.usd_per_s
        return round(billed_duration(m, duration_s) * price, 4)

    async def image_to_video(self, frame: bytes, prompt: str, duration_s: float,
                             last_frame: bytes | None = None, native_audio: bool = False,
                             **opts) -> ProviderResult:
        m = model_by_key(opts.get("model"))
        billed = billed_duration(m, duration_s)
        negative = opts.get("negative_prompt", "")
        seed = opts.get("seed")
        try:
            body: dict = {"prompt": prompt,
                          m.image_field: await self.session.upload(frame, image_mime(frame),
                                                                   "start.png")}
            if last_frame is not None and m.end_field:
                body[m.end_field] = await self.session.upload(last_frame, image_mime(last_frame),
                                                              "end.png")
            if m.frames_mode:
                body["num_frames"] = round(billed * WAN_FPS)
                body["frames_per_second"] = WAN_FPS
                body["resolution"] = "720p"
            else:
                body["duration"] = str(int(billed))
            if m.key.startswith("seedance"):
                body["resolution"] = "720p"
                if opts.get("aspect"):
                    body["aspect_ratio"] = opts["aspect"]
            if m.supports_audio_flag:
                body["generate_audio"] = bool(native_audio)  # FR-006-02
            if negative and not m.key.startswith("seedance"):
                body["negative_prompt"] = negative
            if seed is not None and m.supports_seed:
                body["seed"] = int(seed)
            out = await self.session.run(m.endpoint, body)
            url = (out.get("video") or {}).get("url")
            if not url:
                raise VideoError(f"{m.title}: fal.ai не повернув відео")
            data = await self.session.download(url)
        except FalError as e:
            raise VideoError(str(e)) from e
        price = m.usd_per_s_audio if native_audio else m.usd_per_s
        return ProviderResult(
            data=data, mime="video/mp4", provider=self.name, model=m.endpoint,
            seed=out.get("seed", seed if m.supports_seed else None),
            cost_usd=round(billed * price, 4), duration_s=billed, license=m.license,
            commercial_ok=m.commercial_ok,
            params={"model_key": m.key, "billed_s": billed, "requested_s": duration_s,
                    "native_audio": native_audio, "negative_prompt": negative,
                    "end_frame": last_frame is not None},
        )


class FalLipSync:
    """US-006-04: кадр + аудіо репліки → ліпсінк (OmniHuman v2, аудіо 4–300 с)."""

    name = "fal"

    def __init__(self, session: FalSession | None = None):
        self.session = session or FalSession()

    def estimate_cost(self, audio_s: float) -> float:
        return round(max(audio_s, LIPSYNC_MIN_AUDIO_S) * LIPSYNC_USD_PER_S, 4)

    async def lipsync(self, image_or_video: bytes, audio: bytes, **opts) -> ProviderResult:
        from app.voice.audio import pad_to_wav, probe_duration

        duration = await asyncio.to_thread(probe_duration, audio)
        if duration > LIPSYNC_MAX_AUDIO_S:
            raise VideoError("Аудіо довше за 300 с — розбийте шот")
        if duration < LIPSYNC_MIN_AUDIO_S:  # OmniHuman вимагає ≥ 4 с — доповнюємо тишею
            audio = await asyncio.to_thread(pad_to_wav, audio, LIPSYNC_MIN_AUDIO_S)
        billed = max(duration, LIPSYNC_MIN_AUDIO_S)
        try:
            body = {
                "image_url": await self.session.upload(image_or_video, image_mime(image_or_video),
                                                       "face.png"),
                "audio_url": await self.session.upload(audio, "audio/wav", "line.wav"),
            }
            if opts.get("prompt"):
                body["prompt"] = opts["prompt"]
            out = await self.session.run(LIPSYNC_ENDPOINT, body)
            url = (out.get("video") or {}).get("url")
            if not url:
                raise VideoError("OmniHuman: fal.ai не повернув відео")
            data = await self.session.download(url)
        except FalError as e:
            raise VideoError(str(e)) from e
        billed = float(out.get("duration") or billed)
        return ProviderResult(
            data=data, mime="video/mp4", provider=self.name, model=LIPSYNC_ENDPOINT,
            cost_usd=round(billed * LIPSYNC_USD_PER_S, 4), duration_s=billed,
            license="bytedance-fal-commercial", commercial_ok=True,
            params={"audio_s": duration, "billed_s": billed, "padded": duration < 4},
        )
