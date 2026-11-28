"""T2: адаптер fal.ai через httpx.MockTransport — без мережі й без витрат."""

import json

import httpx
import pytest

from app.config import get_settings
from app.providers.fake import png
from app.providers.fal_image import FalImage, ImageError, model_license

IMG = png(8, 8, 1)


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("FAL_KEY", "fal-test")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def fal(calls: list, status=200, payload=None):
    payload = payload if payload is not None else {
        "images": [{"url": "https://v3.fal.media/files/x.png", "width": 1280, "height": 720,
                    "content_type": "image/png"}], "seed": 42}

    def handle(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        if req.url.host == "v3.fal.media":
            return httpx.Response(200, content=IMG)
        return httpx.Response(status, json=payload)
    return httpx.MockTransport(handle)


async def test_text_to_image_uses_klein():
    calls = []
    res = await FalImage(transport=fal(calls)).generate("hedgehog", aspect="16:9", seed=5,
                                                        negative_prompt="text")
    submit, download = calls
    assert str(submit.url) == "https://fal.run/fal-ai/flux-2/klein/4b"
    assert submit.headers["authorization"] == "Key fal-test"
    body = json.loads(submit.content)
    assert body == {"prompt": "hedgehog\nAvoid: text", "num_images": 1, "output_format": "png",
                    "image_size": "landscape_16_9", "seed": 5}
    assert download.url.host == "v3.fal.media"
    assert res.data == IMG and res.seed == 42
    assert res.cost_usd == pytest.approx(1280 * 720 / 1e6 * 0.005)
    assert (res.license, res.commercial_ok) == ("apache-2.0", True)


async def test_refs_use_nano_banana_with_data_uris():
    calls = []
    res = await FalImage(transport=fal(calls)).generate("same hedgehog", refs=[IMG] * 20,
                                                        aspect="3:4")
    body = json.loads(calls[0].content)
    assert str(calls[0].url) == "https://fal.run/fal-ai/nano-banana-pro/edit"
    assert len(body["image_urls"]) == 14  # ліміт референсів
    assert body["image_urls"][0].startswith("data:image/png;base64,")
    assert body["aspect_ratio"] == "3:4"
    assert res.cost_usd == 0.15


async def test_noncommercial_model_flagged(monkeypatch):  # FR-004-04
    monkeypatch.setenv("FAL_IMAGE_MODEL", "fal-ai/flux/dev")
    get_settings.cache_clear()
    res = await FalImage(transport=fal([])).generate("x")
    assert res.commercial_ok is False
    assert model_license("some/new-model") == ("unknown", False)


@pytest.mark.parametrize(("status", "payload", "msg"), [
    (403, {"detail": "bad key"}, "403"),
    (200, {"images": []}, "не повернув"),
])
async def test_errors(status, payload, msg):
    with pytest.raises(ImageError, match=msg):
        await FalImage(transport=fal([], status=status, payload=payload)).generate("x")
