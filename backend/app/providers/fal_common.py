"""Спільний клієнт fal.ai через офіційний SDK `fal-client` (Конституція ст. 3: лише в адаптерах).

- Файли — у CDN fal (`AsyncClient.upload`), а не data URI.
- Черга: `submit` → `handle.get()`.
- FR-006-06: до 3 спроб з паузою 1 → 2 → 4 с, лише для мережевих збоїв і HTTP 429/5xx.
  Подання повторюється тільки доки запит не прийнято; очікування результату повторюється
  на тому самому запиті — повторне подання означало б подвійну оплату.
"""

import asyncio
from collections.abc import Awaitable, Callable

import fal_client
import httpx

from app.config import get_settings

ATTEMPTS = 3
BASE_DELAY_S = 1.0
RESULT_TIMEOUT_S = 15 * 60
POLL_INTERVAL_S = 3.0


class FalError(Exception):
    pass


def retryable(e: Exception) -> bool:
    if isinstance(e, httpx.TransportError):
        return True
    if isinstance(e, fal_client.FalClientHTTPError):
        return e.status_code == 429 or e.status_code >= 500
    return False


async def with_retries[T](fn: Callable[[], Awaitable[T]], what: str,
                          sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> T:
    for attempt in range(ATTEMPTS):
        try:
            return await fn()
        except Exception as e:
            if not retryable(e):
                raise FalError(f"fal.ai ({what}): {e}") from e
            if attempt == ATTEMPTS - 1:
                raise FalError(f"fal.ai ({what}) недоступний після {ATTEMPTS} спроб: {e}") from e
            await sleep(BASE_DELAY_S * 2**attempt)
    raise AssertionError("unreachable")


class FalSession:
    def __init__(self, client=None, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 http_transport: httpx.AsyncBaseTransport | None = None):
        self.client = client or fal_client.AsyncClient(key=get_settings().fal_key or None)
        self.sleep = sleep
        self.http_transport = http_transport

    async def upload(self, data: bytes, content_type: str, file_name: str) -> str:
        return await with_retries(lambda: self.client.upload(data, content_type, file_name),
                                  "upload", self.sleep)

    async def run(self, endpoint: str, arguments: dict) -> dict:
        handle = await with_retries(lambda: self.client.submit(endpoint, arguments),
                                    f"submit {endpoint}", self.sleep)

        async def wait() -> dict:
            return await asyncio.wait_for(handle.get(interval=POLL_INTERVAL_S),
                                          RESULT_TIMEOUT_S)
        try:
            return await with_retries(wait, f"result {endpoint}", self.sleep)
        except TimeoutError as e:
            raise FalError(f"fal.ai ({endpoint}): немає результату за "
                           f"{RESULT_TIMEOUT_S // 60} хв — перевірте задачу в кабінеті fal") from e

    async def download(self, url: str) -> bytes:
        async def get() -> bytes:
            async with httpx.AsyncClient(transport=self.http_transport, timeout=300) as c:
                r = await c.get(url)
                r.raise_for_status()
                return r.content
        return await with_retries(get, "download", self.sleep)
