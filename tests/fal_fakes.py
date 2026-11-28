"""Підставний клієнт fal SDK: запам'ятовує виклики, вміє імітувати збої."""

import fal_client
import httpx

from app.providers.fal_common import FalSession

MEDIA = b"\x00\x00\x00\x18ftypmp42fake-video"


def http_error(status: int) -> fal_client.FalClientHTTPError:
    resp = httpx.Response(status, request=httpx.Request("POST", "https://queue.fal.run/x"))
    return fal_client.FalClientHTTPError("boom", status, {}, response=resp)


class Handle:
    def __init__(self, client, result):
        self.client, self.result = client, result

    async def get(self, interval: float = 0.1):
        self.client.gets += 1
        if self.client.get_errors:
            raise self.client.get_errors.pop(0)
        return self.result


class FakeFalClient:
    def __init__(self, result: dict | None = None, submit_errors=(), get_errors=()):
        self.result = result if result is not None else {
            "video": {"url": "https://v3.fal.media/files/out.mp4"}, "seed": 11,
            "images": [{"url": "https://v3.fal.media/files/out.png", "width": 1280,
                        "height": 720, "content_type": "image/png"}]}
        self.submit_errors, self.get_errors = list(submit_errors), list(get_errors)
        self.uploads: list[tuple[bytes, str, str]] = []
        self.submits: list[tuple[str, dict]] = []
        self.gets = 0

    async def upload(self, data, content_type, file_name=None):
        self.uploads.append((data, content_type, file_name))
        return f"https://v3b.fal.media/files/b/up/{len(self.uploads)}_{file_name}"

    async def submit(self, application, arguments, **kw):
        if self.submit_errors:
            raise self.submit_errors.pop(0)
        self.submits.append((application, arguments))
        return Handle(self, self.result)


def session(client: FakeFalClient, media: bytes = MEDIA) -> tuple[FalSession, list[float]]:
    sleeps: list[float] = []

    async def sleep(s):
        sleeps.append(s)

    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=media))
    return FalSession(client=client, sleep=sleep, http_transport=transport), sleeps
