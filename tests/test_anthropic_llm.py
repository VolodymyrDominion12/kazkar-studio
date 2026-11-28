"""T7: адаптер Claude з підставним клієнтом — без мережі й без витрат."""

from types import SimpleNamespace as NS

import pytest

from app.providers.anthropic_llm import FALLBACK_BETA, AnthropicLLM, cost_usd
from app.providers.base import LLMError
from app.schemas import AgeCheckOut


def response(stop_reason="end_turn", text="Сценарій", parsed=None, model="claude-opus-5-5"):
    return NS(
        stop_reason=stop_reason, stop_details=None, model=model,
        content=[NS(type="thinking", thinking=""), NS(type="text", text=text)],
        usage=NS(input_tokens=1000, output_tokens=500,
                 cache_read_input_tokens=0, cache_creation_input_tokens=0),
        parsed_output=parsed,
    )


class FakeMessages:
    def __init__(self, resp):
        self.resp, self.calls = resp, []

    async def create(self, **kw):
        self.calls.append(kw)
        return self.resp

    async def parse(self, **kw):
        self.calls.append(kw)
        return self.resp


def llm_with(resp) -> tuple[AnthropicLLM, FakeMessages]:
    msgs = FakeMessages(resp)
    return AnthropicLLM(client=NS(beta=NS(messages=msgs)), model="claude-opus-5-5",
                        effort="high"), msgs


async def test_complete_sends_expected_request_and_counts_cost():
    llm, msgs = llm_with(response(text="  # Сцена 1  "))
    res = await llm.complete("система", "ідея")
    assert res.value == "# Сцена 1"
    [kw] = msgs.calls
    assert kw["model"] == "claude-opus-5-5"
    assert kw["system"] == "система"
    assert kw["messages"] == [{"role": "user", "content": "ідея"}]
    assert kw["output_config"] == {"effort": "high"}
    assert kw["betas"] == [FALLBACK_BETA] and kw["fallbacks"] == "default"
    # 1000 × $4/M + 500 × $20/M
    assert res.cost_usd == pytest.approx(0.004 + 0.01)
    assert (res.provider, res.input_tokens, res.output_tokens) == ("anthropic", 1000, 500)


async def test_structured_passes_schema_and_returns_parsed():
    parsed = AgeCheckOut(ok=True, warnings=[])
    llm, msgs = llm_with(response(parsed=parsed))
    res = await llm.structured("s", "текст", AgeCheckOut)
    assert res.value is parsed
    assert msgs.calls[0]["output_format"] is AgeCheckOut


async def test_cost_uses_model_that_answered():  # після fallback відповідає інша модель
    llm, _ = llm_with(response(model="claude-opus-4-8"))
    res = await llm.complete("s", "p")
    assert res.model == "claude-opus-4-8"
    assert res.cost_usd == pytest.approx((1000 * 5 + 500 * 25) / 1e6)


@pytest.mark.parametrize(("stop", "msg"), [("refusal", "відмовилась"), ("max_tokens", "обрізано")])
async def test_bad_stop_reasons_raise(stop, msg):
    llm, _ = llm_with(response(stop_reason=stop))
    with pytest.raises(LLMError, match=msg):
        await llm.complete("s", "p")


async def test_structured_without_parsed_output_raises():
    llm, _ = llm_with(response(parsed=None))
    with pytest.raises(LLMError):
        await llm.structured("s", "p", AgeCheckOut)


def test_cost_with_cache():
    usage = NS(input_tokens=0, output_tokens=0, cache_read_input_tokens=1_000_000,
               cache_creation_input_tokens=0)
    assert cost_usd("claude-opus-5-5", usage) == pytest.approx(0.4)


def test_registry_uses_fake_without_key(monkeypatch):
    from app.config import get_settings
    from app.providers import registry

    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    get_settings.cache_clear()
    assert registry.get("llm").name == "fake-llm"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    get_settings.cache_clear()
    try:
        assert registry.get("llm").name == "anthropic"
    finally:
        get_settings.cache_clear()
