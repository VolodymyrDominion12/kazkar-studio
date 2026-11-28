"""Адаптер зображень fal (spec 004) через SDK: референси — у CDN fal, не data URI."""

import pytest

from app.config import get_settings
from app.providers.fake import png
from app.providers.fal_image import FalImage, ImageError, model_license
from fal_fakes import FakeFalClient, session

IMG = png(8, 8, 1)


async def test_text_to_image_uses_klein():
    c = FakeFalClient()
    s, _ = session(c, media=IMG)
    res = await FalImage(session=s).generate("hedgehog", aspect="16:9", seed=5,
                                             negative_prompt="text")
    [(endpoint, body)] = c.submits
    assert endpoint == "fal-ai/flux-2/klein/4b"
    assert body == {"prompt": "hedgehog\nAvoid: text", "num_images": 1, "output_format": "png",
                    "image_size": "landscape_16_9", "seed": 5}
    assert c.uploads == []
    assert res.data == IMG and res.seed == 11
    assert res.cost_usd == pytest.approx(1280 * 720 / 1e6 * 0.005)
    assert (res.license, res.commercial_ok) == ("apache-2.0", True)


async def test_refs_uploaded_for_nano_banana():
    c = FakeFalClient()
    s, _ = session(c, media=IMG)
    res = await FalImage(session=s).generate("same hedgehog", refs=[IMG] * 20, aspect="3:4")
    [(endpoint, body)] = c.submits
    assert endpoint == "fal-ai/nano-banana-pro/edit"
    assert len(body["image_urls"]) == 14 == len(c.uploads)  # ліміт референсів
    assert all(u.startswith("https://v3b.fal.media/") for u in body["image_urls"])
    assert body["aspect_ratio"] == "3:4" and res.cost_usd == 0.15


async def test_noncommercial_model_flagged(monkeypatch):  # FR-004-04
    monkeypatch.setenv("FAL_IMAGE_MODEL", "fal-ai/flux/dev")
    get_settings.cache_clear()
    try:
        s, _ = session(FakeFalClient(), media=IMG)
        res = await FalImage(session=s).generate("x")
    finally:
        get_settings.cache_clear()
    assert res.commercial_ok is False
    assert model_license("some/new-model") == ("unknown", False)


async def test_empty_result():
    s, _ = session(FakeFalClient(result={"images": []}), media=IMG)
    with pytest.raises(ImageError, match="не повернув"):
        await FalImage(session=s).generate("x")
