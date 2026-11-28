"""Fake-адаптери: дозволяють запускати й тестувати весь процес без ключів і без витрат."""

from typing import ClassVar

from app.providers.base import ProviderResult, T


class FakeLLM:
    name = "fake-llm"

    async def complete(self, system: str, prompt: str) -> str:
        return f"[чернетка] {prompt[:200]}"

    async def structured(self, system: str, prompt: str, schema: type[T]) -> T:
        # Детермінований результат для тестів (AC-002-02)
        sample = {
            "shots": [
                {"scene": 1, "duration_s": 5, "framing": "wide",
                 "action": "Їжачок прокидається в норі", "camera": "slow push-in"},
                {"scene": 1, "duration_s": 6, "framing": "close-up",
                 "action": "Їжачок позіхає", "camera": "locked-off",
                 "characters": ["Їжачок"], "dialogue": "Ой, вже ранок!"},
                {"scene": 1, "duration_s": 4, "framing": "medium",
                 "action": "Їжачок вибігає з нори", "camera": "gentle pan"},
            ]
        }
        return schema.model_validate(sample)


class FakeTTS:
    name = "fake-tts"

    async def synthesize(self, text: str, voice_id: str, **opts) -> ProviderResult:
        # Грубо: ~14 символів на секунду української мови
        return ProviderResult(
            data=b"", mime="audio/wav", provider=self.name, model="fake",
            duration_s=max(1.0, len(text) / 14), license="test", commercial_ok=True,
        )


class FakeImage:
    name = "fake-image"

    async def generate(self, prompt, refs=None, aspect="16:9", **opts) -> ProviderResult:
        return ProviderResult(data=b"", mime="image/png", provider=self.name, model="fake",
                              seed=42, license="test", commercial_ok=True)


class FakeVideo:
    name = "fake-video"
    price_per_s: ClassVar[dict[str, float]] = {"720p": 0.10, "1080p": 0.20}

    async def image_to_video(self, frame, prompt, duration_s, last_frame=None,
                             native_audio=False, **opts) -> ProviderResult:
        return ProviderResult(
            data=b"", mime="video/mp4", provider=self.name, model="fake", seed=7,
            cost_usd=self.estimate_cost(duration_s), duration_s=duration_s,
            license="test", commercial_ok=True,
        )

    def estimate_cost(self, duration_s: float, resolution: str = "720p") -> float:
        return round(duration_s * self.price_per_s.get(resolution, 0.10), 4)
