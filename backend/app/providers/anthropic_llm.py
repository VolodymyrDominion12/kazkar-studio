"""Адаптер Anthropic Claude для `LLMProvider` (FR-002-01).

Єдине місце, де імпортується SDK Anthropic (Конституція ст. 3).
- Структуровані відповіді: `messages.parse(output_format=<Pydantic-схема>)`.
- Серверний fallback на випадок відмови класифікатора (`fallbacks="default"`).
- Вартість рахується з `usage` за прайсом моделі, яка фактично відповіла.
"""

import anthropic
from pydantic import BaseModel

from app.config import get_settings
from app.providers.base import LLMError, LLMResult, T

FALLBACK_BETA = "server-side-fallback-2026-07-01"

# $ за 1M токенів (вхід, вихід) — https://platform.claude.com/docs/en/about-claude/pricing
PRICES_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
}


def cost_usd(model: str, usage) -> float:
    price_in, price_out = PRICES_PER_MTOK.get(model, PRICES_PER_MTOK["claude-opus-5-5"])
    cached_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    cached_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    total = (
        usage.input_tokens * price_in
        + cached_read * price_in * 0.1
        + cached_write * price_in * 1.25
        + usage.output_tokens * price_out
    )
    return round(total / 1_000_000, 6)


class AnthropicLLM:
    name = "anthropic"

    def __init__(self, client=None, model: str | None = None, effort: str | None = None):
        s = get_settings()
        self.client = client or anthropic.AsyncAnthropic(api_key=s.anthropic_api_key or None)
        self.model = model or s.anthropic_model
        self.effort = effort or s.anthropic_effort

    def _params(self, system: str, prompt: str) -> dict:
        return {
            "model": self.model,
            "max_tokens": 16000,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": {"effort": self.effort},
            "betas": [FALLBACK_BETA],
            "fallbacks": "default",
        }

    def _check(self, response) -> None:
        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            why = getattr(details, "explanation", None) or "без пояснення"
            raise LLMError(f"Модель відмовилась відповідати: {why}")
        if response.stop_reason == "max_tokens":
            raise LLMError("Відповідь обрізано (max_tokens) — скоротіть сценарій")

    def _result(self, response, value) -> LLMResult:
        return LLMResult(
            value=value, provider=self.name, model=response.model,
            cost_usd=cost_usd(response.model, response.usage),
            input_tokens=response.usage.input_tokens, output_tokens=response.usage.output_tokens,
        )

    async def complete(self, system: str, prompt: str) -> LLMResult[str]:
        try:
            response = await self.client.beta.messages.create(**self._params(system, prompt))
        except anthropic.APIError as e:
            raise LLMError(f"Помилка Claude API: {e}") from e
        self._check(response)
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        if not text:
            raise LLMError("Claude повернув порожню відповідь")
        return self._result(response, text)

    async def structured(self, system: str, prompt: str, schema: type[T]) -> LLMResult[T]:
        try:
            response = await self.client.beta.messages.parse(
                **self._params(system, prompt), output_format=schema
            )
        except anthropic.APIError as e:
            raise LLMError(f"Помилка Claude API: {e}") from e
        self._check(response)
        parsed = response.parsed_output
        if not isinstance(parsed, BaseModel):
            raise LLMError("Claude не повернув структуровану відповідь")
        return self._result(response, parsed)
