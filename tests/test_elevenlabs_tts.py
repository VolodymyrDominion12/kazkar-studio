"""T5: адаптер ElevenLabs через httpx.MockTransport — без мережі й без витрат."""

import json

import httpx
import pytest

from app.config import get_settings
from app.providers.elevenlabs_tts import ElevenLabsTTS, TTSError


@pytest.fixture
def settings(monkeypatch):
    def apply(**env):
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        get_settings.cache_clear()
    monkeypatch.setenv("ELEVENLABS_API_KEY", "xi-test")
    apply()
    yield apply
    get_settings.cache_clear()


def transport(captured: list, status=200, body=b"ID3fake-mp3"):
    def handle(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(status, content=body)
    return httpx.MockTransport(handle)


async def test_request_shape(settings):
    settings(ELEVENLABS_MODEL="eleven_v4", ELEVENLABS_PLAN="starter")
    calls = []
    tts = ElevenLabsTTS(transport=transport(calls))
    res = await tts.synthesize("Привіт!", "voice123",
                               settings={"stability": 0.4, "speed": 0.9, "seed": 7, "junk": 1})
    [req] = calls
    assert req.method == "POST"
    assert req.url.path == "/v1/text-to-speech/voice123"
    assert req.url.params["output_format"] == "mp3_44100_128"
    assert req.headers["xi-api-key"] == "xi-test"
    body = json.loads(req.content)
    assert body == {"text": "Привіт!", "model_id": "eleven_v4", "language_code": "uk",
                    "voice_settings": {"stability": 0.4, "speed": 0.9}, "seed": 7}
    assert res.data == b"ID3fake-mp3" and res.mime == "audio/mpeg"
    assert res.commercial_ok is True and res.license == "elevenlabs-starter"
    assert res.cost_usd == pytest.approx(7 / 1000 * 0.20)


async def test_free_plan_is_not_commercial(settings):  # FR-003-04
    settings(ELEVENLABS_PLAN="free")
    res = await ElevenLabsTTS(transport=transport([])).synthesize("Так", "v")
    assert res.commercial_ok is False and res.license == "elevenlabs-free"


async def test_multilingual_v2_omits_language_code(settings):
    settings(ELEVENLABS_MODEL="eleven_multilingual_v2")
    calls = []
    tts = ElevenLabsTTS(transport=transport(calls))
    await tts.synthesize("Так", "v")
    assert "language_code" not in json.loads(calls[0].content)
    assert tts.supports_tags is False


async def test_default_voice_and_missing_voice(settings):
    settings(ELEVENLABS_DEFAULT_VOICE_ID="")
    with pytest.raises(TTSError, match="voice_id"):
        await ElevenLabsTTS(transport=transport([])).synthesize("Так", "")
    settings(ELEVENLABS_DEFAULT_VOICE_ID="dflt")
    calls = []
    await ElevenLabsTTS(transport=transport(calls)).synthesize("Так", "")
    assert calls[0].url.path.endswith("/dflt")


async def test_api_error_is_reported(settings):
    tts = ElevenLabsTTS(transport=transport([], status=401, body=b'{"detail":"invalid key"}'))
    with pytest.raises(TTSError, match="401"):
        await tts.synthesize("Так", "v")
