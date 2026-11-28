"""Адаптер ElevenLabs для `TTSProvider` (FR-003-03, FR-003-04).

API: POST https://api.elevenlabs.io/v1/text-to-speech/{voice_id}, заголовок `xi-api-key`.
"""

import httpx

from app.config import get_settings
from app.providers.base import ProviderResult

API_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
OUTPUT_FORMAT = "mp3_44100_128"
VOICE_SETTING_KEYS = ("stability", "similarity_boost", "style", "use_speaker_boost", "speed")
NO_LANGUAGE_CODE = {"eleven_multilingual_v2"}  # ці моделі відхиляють language_code


class TTSError(Exception):
    pass


class ElevenLabsTTS:
    name = "elevenlabs"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        s = get_settings()
        self.api_key = s.elevenlabs_api_key
        self.model = s.elevenlabs_model
        self.plan = s.elevenlabs_plan.strip().lower()
        self.usd_per_1k = s.elevenlabs_usd_per_1k_chars
        self.default_voice = s.elevenlabs_default_voice_id
        self.supports_tags = self.model in {
            m.strip() for m in s.elevenlabs_tag_models.split(",") if m.strip()
        }
        self.transport = transport

    async def synthesize(self, text: str, voice_id: str, **opts) -> ProviderResult:
        voice_id = voice_id or self.default_voice
        if not voice_id:
            raise TTSError("Не задано voice_id ElevenLabs — вкажіть голос у касті персонажа")
        settings = opts.get("settings") or {}
        body: dict = {"text": text, "model_id": self.model}
        if self.model not in NO_LANGUAGE_CODE:
            body["language_code"] = "uk"
        voice_settings = {k: settings[k] for k in VOICE_SETTING_KEYS if k in settings}
        if voice_settings:
            body["voice_settings"] = voice_settings
        if settings.get("seed") is not None:
            body["seed"] = int(settings["seed"])

        async with httpx.AsyncClient(transport=self.transport, timeout=120) as client:
            try:
                r = await client.post(
                    API_URL.format(voice_id=voice_id),
                    params={"output_format": OUTPUT_FORMAT},
                    headers={"xi-api-key": self.api_key, "accept": "audio/mpeg"},
                    json=body,
                )
            except httpx.HTTPError as e:
                raise TTSError(f"ElevenLabs недоступний: {e}") from e
        if r.status_code != 200:
            raise TTSError(f"ElevenLabs {r.status_code}: {r.text[:300]}")

        commercial = self.plan not in ("", "free")  # FR-003-04
        return ProviderResult(
            data=r.content, mime="audio/mpeg", provider=self.name, model=self.model,
            seed=body.get("seed"),
            cost_usd=round(len(text) / 1000 * self.usd_per_1k, 6),
            params={"voice_id": voice_id, "voice_settings": voice_settings,
                    "output_format": OUTPUT_FORMAT, "plan": self.plan},
            license=f"elevenlabs-{self.plan or 'unknown'}", commercial_ok=commercial,
        )
