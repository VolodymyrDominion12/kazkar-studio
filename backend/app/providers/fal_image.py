"""Адаптер fal.ai для `ImageProvider` (FR-004-01, FR-004-04).

- Без референсів: FLUX.2 Klein 4B (`fal-ai/flux-2/klein/4b`, Apache 2.0, $0.005/МП).
- З референсами: Nano Banana Pro edit (`fal-ai/nano-banana-pro/edit`, $0.15/зображення).
Виклик синхронний — `POST https://fal.run/{endpoint}` — бо ми вже у фоновій задачі.
"""

import base64

import httpx

from app.config import get_settings
from app.providers.base import ProviderResult

RUN_URL = "https://fal.run/{endpoint}"
KLEIN_SIZES = {"16:9": "landscape_16_9", "9:16": "portrait_16_9", "1:1": "square_hd",
               "4:3": "landscape_4_3", "3:4": "portrait_4_3"}
MAX_REFS = 14  # ліміт референсів Nano Banana


# Ліцензії моделей (FR-004-04). Невідома модель вважається некомерційною, доки не перевірено.
MODEL_LICENSES: dict[str, tuple[str, bool]] = {
    "fal-ai/flux-2/klein/4b": ("apache-2.0", True),
    "fal-ai/nano-banana-pro/edit": ("google-gemini-api", True),
    "fal-ai/nano-banana-pro": ("google-gemini-api", True),
    "fal-ai/flux-2/klein/9b": ("flux-non-commercial", False),
    "fal-ai/flux/dev": ("flux-1-dev-non-commercial", False),
    "fal-ai/flux-2/dev": ("flux-dev-non-commercial", False),
}


def model_license(model: str) -> tuple[str, bool]:
    return MODEL_LICENSES.get(model, ("unknown", False))


def _megapixels(img: dict) -> float:
    w, h = img.get("width"), img.get("height")
    return (w * h / 1_000_000) if w and h else 1.0


def _data_uri(data: bytes) -> str:
    mime = "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


class ImageError(Exception):
    pass


class FalImage:
    name = "fal"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        s = get_settings()
        self.key = s.fal_key
        self.t2i_model = s.fal_image_model
        self.edit_model = s.fal_edit_model
        self.usd_per_mp = s.fal_t2i_usd_per_mp
        self.usd_per_edit = s.fal_edit_usd_per_image
        self.transport = transport

    async def generate(self, prompt: str, refs: list[bytes] | None = None, aspect: str = "16:9",
                       **opts) -> ProviderResult:
        refs = (refs or [])[:MAX_REFS]
        negative = opts.get("negative_prompt", "")
        full_prompt = f"{prompt}\nAvoid: {negative}" if negative else prompt
        seed = opts.get("seed")
        if refs:
            model = self.edit_model
            body: dict = {"prompt": full_prompt, "image_urls": [_data_uri(r) for r in refs],
                          "num_images": 1, "aspect_ratio": aspect, "output_format": "png",
                          "resolution": opts.get("resolution", "1K")}
        else:
            model = self.t2i_model
            body = {"prompt": full_prompt, "num_images": 1, "output_format": "png",
                    "image_size": KLEIN_SIZES.get(aspect, "landscape_4_3")}
        if seed is not None:
            body["seed"] = int(seed)

        async with httpx.AsyncClient(transport=self.transport, timeout=300) as client:
            try:
                r = await client.post(RUN_URL.format(endpoint=model), json=body,
                                      headers={"Authorization": f"Key {self.key}"})
                if r.status_code != 200:
                    raise ImageError(f"fal.ai {r.status_code}: {r.text[:300]}")
                out = r.json()
                images = out.get("images") or []
                if not images or not images[0].get("url"):
                    raise ImageError("fal.ai не повернув зображення")
                img = images[0]
                file = await client.get(img["url"])
                if file.status_code != 200:
                    raise ImageError(f"Не вдалося завантажити результат fal.ai ({file.status_code})")
            except httpx.HTTPError as e:
                raise ImageError(f"fal.ai недоступний: {e}") from e

        if refs:
            cost = self.usd_per_edit
        else:
            cost = round(_megapixels(img) * self.usd_per_mp, 6)
        lic, commercial = model_license(model)
        return ProviderResult(
            data=file.content, mime=img.get("content_type") or "image/png", provider=self.name,
            model=model, seed=out.get("seed", seed), cost_usd=cost, license=lic,
            commercial_ok=commercial,
            params={"aspect": aspect, "refs": len(refs), "width": img.get("width"),
                    "height": img.get("height"), "negative_prompt": negative},
        )
