"""FR-010-01: кожен адаптер повертає файл + дані для журналу й бюджету."""

import pytest

from app.providers import fake, registry
from app.providers.base import LLMResult, ProviderResult
from app.schemas import AgeCheckOut


@pytest.mark.parametrize(("kind", "call"), [
    ("tts", lambda p: p.synthesize("Привіт!", "voice")),
    ("image", lambda p: p.generate("hedgehog", aspect="16:9", negative_prompt="text")),
    ("video", lambda p: p.image_to_video(b"", "move", duration_s=3)),
])
async def test_media_adapters_fill_provider_result(kind, call):
    res = await call(registry.get(kind))
    assert isinstance(res, ProviderResult)
    assert res.provider and res.model and res.license
    assert res.cost_usd >= 0 and isinstance(res.commercial_ok, bool)
    if kind != "video":  # FakeVideo — заглушка до spec 006
        assert res.data and res.mime


async def test_image_result_keeps_negative_prompt():  # FR-010-02
    res = await fake.FakeImage().generate("x", negative_prompt="watermark")
    assert res.params["negative_prompt"] == "watermark"


async def test_llm_adapter_reports_cost():
    llm = registry.get("llm")
    for res in (await llm.complete("s", "p"),
                await llm.structured("s", "текст", AgeCheckOut)):
        assert isinstance(res, LLMResult) and res.provider and res.model and res.cost_usd >= 0
