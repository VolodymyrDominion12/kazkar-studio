"""Fake-адаптери: дозволяють запускати й тестувати весь процес без ключів і без витрат."""

import hashlib
from typing import ClassVar

from app.providers.base import (
    LLMResult,
    ProviderResult,
    PublishError,
    RemoteStatus,
    T,
    UploadMeta,
)

# Слова, на які реагує фейкова вікова перевірка (справжню робить LLM)
_SCARY = ("кров", "смерт", "вбив", "збро", "монстр з'їв")


class FakeLLM:
    """Детермінований LLM для тестів і роботи без ключів (AC-002-02)."""

    name = "fake-llm"

    async def complete(self, system: str, prompt: str) -> LLMResult[str]:
        lines = [ln for ln in prompt.strip().splitlines() if ln.strip()]
        idea = lines[-1][:300] if lines else "Нова пригода"
        text = (
            "# Сцена 1. Нора під дубом — ранок\n\n"
            f"_Ідея: {idea}_\n\n"
            "Їжачок прокидається в теплій норі. Сонячний промінь лоскоче йому носа.\n\n"
            "**Їжачок:** Ой, вже ранок!\n\n"
            "Їжачок вибігає з нори назустріч новому дню.\n"
        )
        return LLMResult(value=text, provider=self.name, model="fake")

    async def structured(self, system: str, prompt: str, schema: type[T]) -> LLMResult[T]:
        if schema.__name__ == "PublishMetaDraft":  # spec 009
            first = next((ln.strip("# ").strip() for ln in prompt.splitlines()
                          if ln.startswith("Назва серії:")), "Нова пригода")
            title = first.replace("Назва серії:", "").strip() or "Нова пригода"
            return LLMResult(value=schema.model_validate({
                "title": f"{title} | Казка для малят",
                "description": f"{title}. Тепла історія для дітей 4–7 років: дружба, "
                               "турбота і маленькі відкриття.",
                "tags": ["казка", "мультфільм", "для дітей", "українською"]}),
                provider=self.name, model="fake")
        if schema.__name__ == "AgeCheckOut":
            found = [w for w in _SCARY if w in prompt.lower()]
            data = {"ok": not found,
                    "warnings": [f"Можливо, лячно для дітей: «{w}…»" for w in found]}
        else:
            data = {
                "shots": [
                    {"scene": 1, "location": "Нора під дубом", "duration_s": 5,
                     "framing": "wide", "action": "Їжачок прокидається в норі",
                     "camera": "slow push-in"},
                    {"scene": 1, "location": "Нора під дубом", "duration_s": 6,
                     "framing": "close-up", "action": "Їжачок позіхає", "camera": "locked-off",
                     "characters": ["Їжачок"], "dialogue": "Ой, вже ранок!"},
                    {"scene": 1, "location": "Нора під дубом", "duration_s": 4,
                     "framing": "medium", "action": "Їжачок вибігає з нори",
                     "camera": "gentle pan", "characters": ["Їжачок"]},
                ]
            }
        return LLMResult(value=schema.model_validate(data), provider=self.name, model="fake")


class FakeTTS:
    """Генерує справжній WAV (тихий тон) тривалістю ≈ 14 символів/с — без мережі й витрат."""

    name = "fake"
    supports_tags = True

    async def synthesize(self, text: str, voice_id: str, **opts) -> ProviderResult:
        from app.voice.audio import tone_wav
        from app.voice.text import speech_chars

        duration = round(max(0.8, speech_chars(text) / 14), 2)
        freq = 180 + (sum(map(ord, voice_id or "x")) % 8) * 25  # різні «голоси» — різний тон
        return ProviderResult(
            data=tone_wav(duration, freq=freq), mime="audio/wav", provider=self.name,
            model="fake-tone", duration_s=duration, license="test", commercial_ok=True,
            params={"voice_id": voice_id},
        )


def png(width: int, height: int, seed: int) -> bytes:
    """Справжній PNG без залежностей: діагональний градієнт, кольори залежать від seed."""
    import struct
    import zlib

    r0, g0, b0 = (seed * 37) % 200 + 30, (seed * 91) % 200 + 30, (seed * 53) % 200 + 30
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # фільтр рядка: None
        for x in range(width):
            t = (x + y) * 255 // (width + height)
            rows += bytes(((r0 + t) % 256, (g0 + t // 2) % 256, (b0 + 255 - t) % 256))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b""))


FAKE_SIZES = {"16:9": (640, 360), "9:16": (360, 640), "1:1": (512, 512), "3:4": (384, 512)}


class FakeImage:
    name = "fake"

    async def generate(self, prompt, refs=None, aspect="16:9", **opts) -> ProviderResult:
        seed = opts.get("seed")
        if seed is None:
            seed = sum(map(ord, prompt)) % 10_000
        w, h = FAKE_SIZES.get(aspect, (512, 512))
        return ProviderResult(
            data=png(w, h, seed), mime="image/png", provider=self.name, model="fake-gradient",
            seed=seed, license="test", commercial_ok=True,
            params={"aspect": aspect, "refs": len(refs or []),
                    "negative_prompt": opts.get("negative_prompt", "")},
        )


class FakeVideo:
    """Справжній MP4 (FFmpeg Ken Burns з кадру) з «ціною» $0.10/с — для тестів бюджету."""

    name = "fake"
    price_per_s: ClassVar[dict[str, float]] = {"720p": 0.10, "1080p": 0.20}

    def models(self) -> list:
        return []

    async def image_to_video(self, frame, prompt, duration_s, last_frame=None,
                             native_audio=False, **opts) -> ProviderResult:
        import asyncio

        data = b""
        if frame:
            from app.storyboard.render import Segment, render_animatic

            res = await asyncio.to_thread(
                render_animatic, [Segment(duration_s, opts.get("camera", "slow push-in"), frame)],
                [], None, opts.get("aspect", "16:9"), False)
            data = res.video
        return ProviderResult(
            data=data, mime="video/mp4", provider=self.name, model="fake-kenburns", seed=7,
            cost_usd=self.estimate_cost(duration_s), duration_s=duration_s,
            license="test", commercial_ok=True,
            params={"native_audio": native_audio, "end_frame": last_frame is not None,
                    "model_key": opts.get("model") or "fake",
                    "negative_prompt": opts.get("negative_prompt", "")},
        )

    def estimate_cost(self, duration_s: float, resolution: str = "720p",
                      model: str | None = None, native_audio: bool = False) -> float:
        return round(duration_s * self.price_per_s.get(resolution, 0.10), 4)


class FakeLipSync:
    """Кадр + аудіо → MP4 зі звуком (без справжнього ліпсінку)."""

    name = "fake"

    def estimate_cost(self, audio_s: float) -> float:
        return 0.0

    async def lipsync(self, image_or_video: bytes, audio: bytes, **opts) -> ProviderResult:
        import asyncio

        from app.storyboard.render import Segment, Voice, render_animatic
        from app.voice.audio import probe_duration

        duration = await asyncio.to_thread(probe_duration, audio)
        res = await asyncio.to_thread(
            render_animatic, [Segment(duration, "locked-off", image_or_video)],
            [Voice(0.0, audio)], None, opts.get("aspect", "16:9"), False)
        return ProviderResult(data=res.video, mime="video/mp4", provider=self.name,
                              model="fake-lipsync", duration_s=duration, license="test",
                              commercial_ok=True, params={"audio_s": duration})


class FakeMusic:
    """Справжній WAV: тихий «акорд» потрібної тривалості."""

    name = "fake"

    def estimate_cost(self, duration_s: float) -> float:
        return 0.0

    async def music(self, prompt: str, duration_s: float, **opts) -> ProviderResult:
        from app.voice.audio import tone_wav

        freq = 196 + sum(map(ord, prompt)) % 5 * 22
        return ProviderResult(data=tone_wav(duration_s, freq=freq), mime="audio/wav",
                              provider=self.name, model="fake-music", seed=opts.get("seed"),
                              duration_s=duration_s, license="test", commercial_ok=True,
                              params={"prompt": prompt, "instrumental": opts.get("instrumental")})


class FakeSfx:
    """Фолі-заглушка: короткий високий тон на всю довжину шоту."""

    name = "fake"

    def estimate_cost(self, duration_s: float) -> float:
        return 0.0

    async def foley(self, video: bytes, prompt: str, duration_s: float,
                    **opts) -> ProviderResult:
        from app.voice.audio import tone_wav

        return ProviderResult(data=tone_wav(duration_s, freq=880), mime="audio/wav",
                              provider=self.name, model="fake-foley", duration_s=duration_s,
                              license="test", commercial_ok=True, params={"prompt": prompt})


class FakePublisher:
    """Spec 009: тестовий канал у пам'яті — повний цикл без мережі й квоти Google."""

    name = "fake"
    videos: ClassVar[dict[str, dict]] = {}  # спільне для всіх екземплярів (як справжній канал)
    PLAYLISTS: ClassVar[list[dict]] = [{"id": "PLfake-main", "title": "Пригоди (тестовий плейлист)"},
                 {"id": "PLfake-shorts", "title": "Shorts (тестовий плейлист)"}]

    def auth_url(self, state: str, redirect_uri: str) -> str:
        return f"{redirect_uri}?code=fake-code&state={state}"

    async def exchange_code(self, code: str, redirect_uri: str) -> dict:
        if code != "fake-code":
            raise PublishError("Невірний код авторизації")
        return {"refresh_token": "fake-refresh", "access_token": "fake-access",
                "expires_at": 4102444800}

    async def channel(self, creds: dict) -> dict:
        return {"id": "UCfake", "title": "Тестовий канал (Fake)"}

    async def playlists(self, creds: dict) -> list[dict]:
        return list(self.PLAYLISTS)

    async def upload(self, creds: dict, video: bytes, meta: UploadMeta, session: str = "",
                     on_session=None, on_progress=None) -> str:
        if not video:
            raise PublishError("Порожній файл")
        if on_session:
            await on_session(f"fake://upload/{hashlib.sha1(video).hexdigest()[:12]}")
        if on_progress:
            await on_progress(len(video) // 2, len(video))
            await on_progress(len(video), len(video))
        vid = "fake" + hashlib.sha1(video + meta.title.encode()).hexdigest()[:7]
        FakePublisher.videos[vid] = {"meta": meta, "size": len(video), "thumbnail": None,
                                     "playlists": []}
        return vid

    async def set_thumbnail(self, creds: dict, video_id: str, image: bytes, mime: str) -> None:
        FakePublisher.videos[video_id]["thumbnail"] = (len(image), mime)

    async def add_to_playlist(self, creds: dict, video_id: str, playlist_id: str) -> None:
        FakePublisher.videos[video_id]["playlists"].append(playlist_id)

    async def video_status(self, creds: dict, video_id: str) -> RemoteStatus:
        v = FakePublisher.videos.get(video_id)
        if v is None:
            return RemoteStatus(video_id, "deleted")
        m: UploadMeta = v["meta"]
        return RemoteStatus(video_id, "processed", "succeeded",
                            "private" if m.publish_at else m.privacy, m.publish_at,
                            {"thumbnail": v["thumbnail"], "playlists": v["playlists"]})
