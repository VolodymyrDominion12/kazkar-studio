"""Адаптер fal.ai для `ImageProvider` (FR-004-01, FR-004-04).

- Без референсів: FLUX.2 Klein 4B (`fal-ai/flux-2/klein/4b`, Apache 2.0, $0.005/МП).
- З референсами: Nano Banana Pro edit (`fal-ai/nano-banana-pro/edit`, $0.15/зображення).
Референси завантажуються в CDN fal (spec 006: документований шлях замість data URI).
"""

from app.config import get_settings
from app.providers.base import ProviderResult
from app.providers.fal_common import FalError, FalSession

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


def image_mime(data: bytes) -> str:
    return "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"


class ImageError(Exception):
    pass


class FalImage:
    name = "fal"

    def __init__(self, session: FalSession | None = None):
        s = get_settings()
        self.session = session or FalSession()
        self.t2i_model = s.fal_image_model
        self.edit_model = s.fal_edit_model
        self.usd_per_mp = s.fal_t2i_usd_per_mp
        self.usd_per_edit = s.fal_edit_usd_per_image

    async def generate(self, prompt: str, refs: list[bytes] | None = None, aspect: str = "16:9",
                       **opts) -> ProviderResult:
        refs = (refs or [])[:MAX_REFS]
        negative = opts.get("negative_prompt", "")
        full_prompt = f"{prompt}\nAvoid: {negative}" if negative else prompt
        seed = opts.get("seed")
        try:
            if refs:
                model = self.edit_model
                urls = [await self.session.upload(r, image_mime(r), f"ref_{i}.png")
                        for i, r in enumerate(refs)]
                body: dict = {"prompt": full_prompt, "image_urls": urls, "num_images": 1,
                              "aspect_ratio": aspect, "output_format": "png",
                              "resolution": opts.get("resolution", "1K")}
            else:
                model = self.t2i_model
                body = {"prompt": full_prompt, "num_images": 1, "output_format": "png",
                        "image_size": KLEIN_SIZES.get(aspect, "landscape_4_3")}
            if seed is not None:
                body["seed"] = int(seed)
            out = await self.session.run(model, body)
            images = out.get("images") or []
            if not images or not images[0].get("url"):
                raise ImageError("fal.ai не повернув зображення")
            img = images[0]
            data = await self.session.download(img["url"])
        except FalError as e:
            raise ImageError(str(e)) from e

        cost = self.usd_per_edit if refs else round(_megapixels(img) * self.usd_per_mp, 6)
        lic, commercial = model_license(model)
        return ProviderResult(
            data=data, mime=img.get("content_type") or "image/png", provider=self.name,
            model=model, seed=out.get("seed", seed), cost_usd=cost, license=lic,
            commercial_ok=commercial,
            params={"aspect": aspect, "refs": len(refs), "width": img.get("width"),
                    "height": img.get("height"), "negative_prompt": negative},
        )
