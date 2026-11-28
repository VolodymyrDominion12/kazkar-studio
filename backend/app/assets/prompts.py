"""Промпти зображень (spec 004; стильовий префікс і негативний блок перевикористовує spec 005).

Стильові блоки англійською — так їх найстабільніше розуміють моделі зображень.
"""

from collections import Counter
from dataclasses import dataclass

STYLE_PREFIX = {
    "storybook_2d": "children's storybook 2D illustration, soft watercolor textures, "
                    "gentle outlines, warm cozy palette",
    "claymation": "claymation stop-motion style, handmade plasticine figures, fingerprint "
                  "texture, soft studio lighting, miniature set",
    "cutout": "paper cut-out animation style, layered colored paper, visible paper edges, "
              "flat depth, craft texture",
    "anime": "anime style for kids, clean line art, expressive eyes, bright cel shading",
}

NEGATIVE = ("text, letters, watermark, logo, signature, extra limbs, extra fingers, deformed "
            "hands, distorted face, scary, horror, gore, realistic photo, blurry")

ANGLES = [
    "front view, full body", "three-quarter view from the left, full body",
    "left profile, full body", "back view, full body",
    "three-quarter view from the right, full body", "right profile, full body",
    "close-up portrait, front", "close-up portrait, three-quarter",
    "happy expression, upper body", "surprised expression, upper body",
    "sad expression, upper body", "thinking expression, upper body",
    "walking pose, full body", "running pose, full body", "sitting pose, full body",
    "waving hello, full body", "view from slightly above, full body",
    "low angle view, full body", "looking up, upper body", "holding a small object, upper body",
]
TURNAROUND_DEFAULT = 10
TURNAROUND_MAX = len(ANGLES)

LORA_MIN_IMAGES = 15  # FR-004-03
LORA_MAX_PER_BACKGROUND = 2


@dataclass
class CharacterSpec:
    name: str
    look_md: str = ""
    personality_md: str = ""
    palette: tuple[str, ...] = ()


def style(style_preset: str) -> str:
    return STYLE_PREFIX.get(style_preset, style_preset)


def _palette(colors: tuple[str, ...]) -> str:
    return f"Color palette: {', '.join(colors)}." if colors else ""


def portrait_prompt(style_preset: str, c: CharacterSpec) -> str:
    """US-004-01: еталонний портрет героя."""
    parts = [
        f"{style(style_preset)}.",
        f"Character reference sheet of «{c.name}».",
        f"Appearance (must stay identical): {c.look_md.strip()}" if c.look_md.strip() else "",
        f"Personality: {c.personality_md.strip()}" if c.personality_md.strip() else "",
        _palette(c.palette),
        "Neutral pose, full body, centered, plain light background, even soft lighting.",
    ]
    return " ".join(p for p in parts if p)


def angle_prompt(style_preset: str, c: CharacterSpec, angle: str) -> str:
    """US-004-02: той самий герой у новому ракурсі — однакове світло й костюм."""
    parts = [
        f"{style(style_preset)}.",
        f"The same character «{c.name}» as in the reference images: {angle}.",
        f"Keep identical: {c.look_md.strip()}" if c.look_md.strip() else "",
        _palette(c.palette),
        "Same outfit, same proportions, same colors, same soft lighting, plain background.",
    ]
    return " ".join(p for p in parts if p)


def location_prompt(style_preset: str, name: str, description: str, variant: int) -> str:
    views = ["wide establishing shot", "medium view", "view from a different side",
             "evening light variant"]
    parts = [
        f"{style(style_preset)}.",
        f"Background location «{name}», {views[variant % len(views)]}, no characters.",
        description.strip(),
    ]
    return " ".join(p for p in parts if p)


def dataset_warnings(refs: list[tuple[str, str]]) -> list[str]:
    """FR-004-03: refs = [(angle, background)] затверджених кадрів героя."""
    warnings = []
    if len(refs) < LORA_MIN_IMAGES:
        warnings.append(f"Для LoRA потрібно щонайменше {LORA_MIN_IMAGES} затверджених кадрів, "
                        f"зараз {len(refs)}")
    counts = Counter(bg.strip().casefold() for _, bg in refs if bg.strip())
    for bg, n in counts.items():
        if n > LORA_MAX_PER_BACKGROUND:
            warnings.append(f"Фон «{bg}» зустрічається {n} рази — не більше "
                            f"{LORA_MAX_PER_BACKGROUND}, інакше LoRA «запам'ятає» фон")
    return warnings
