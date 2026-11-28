"""Промпт руху, перевірка формули стабільності (FR-006-07), вибір «трьох шотів» (US-006-01)."""

import re
from dataclasses import dataclass

from app.assets.prompts import style

NEGATIVE_MOTION = ("morphing, flicker, extra limbs, distorted face, sudden cuts, camera shake, "
                   "text, watermark")

FAST_CAMERA = ("orbit", "whip", "fast", "rapid", "spin", "360", "crash zoom", "swoop",
               "обліт", "швидк", "різк")
CALM_CAMERAS = {"locked-off", "static", "slow push-in", "push-in", "slow pull-out", "zoom"}
# Межі між діями в описі: «і», «а потім», «потім», «then», кома між дієсловами
_ACTION_SPLIT = re.compile(r"\s*(?:,|;|\bі\b|\bй\b|\bта\b|\bпотім\b|\bthen\b|\band\b)\s*",
                           re.IGNORECASE)


@dataclass
class MotionShot:
    code: str
    framing: str
    action: str
    camera: str
    branch: str
    duration_s: float
    has_dialogue: bool = False


def motion_prompt(style_preset: str, shot: MotionShot, personalities: list[tuple[str, str]]) -> str:
    """Стиль + одна дія + один рух камери + манера руху героїв (CONCEPT §9)."""
    parts = [f"{style(style_preset)}.", f"{shot.action.strip()}." if shot.action.strip() else "",
             f"Camera: {shot.camera}."]
    for name, manner in personalities:
        if manner.strip():
            parts.append(f"«{name}» moves {manner.strip()}.")
    parts.append("Smooth, consistent motion; keep character design identical to the first frame.")
    return " ".join(p for p in parts if p)


def stability_warnings(action: str, camera: str) -> list[str]:
    """FR-006-07: 1 суб'єкт + 1 дія + 1 рух камери. Лише попередження."""
    warnings = []
    clauses = [c for c in _ACTION_SPLIT.split(action.strip()) if len(c.split()) >= 1 and c]
    if len(clauses) > 1:
        warnings.append(f"У дії {len(clauses)} рухи («{action.strip()[:60]}») — краще один "
                        "рух на шот, інакше модель «пливе»")
    cam = camera.lower()
    if any(k in cam or k in action.lower() for k in FAST_CAMERA):
        warnings.append("Швидкий рух камери (обліт/whip/швидко) — часто дає артефакти")
    return warnings


def pick_three(shots: list[MotionShot]) -> list[MotionShot]:
    """US-006-01: крупний план, загальний план і динамічний шот (без повторів)."""
    chosen: list[MotionShot] = []

    def first(pred) -> None:
        for s in shots:
            if pred(s) and s not in chosen:
                chosen.append(s)
                return

    first(lambda s: s.framing in ("close-up", "extreme close-up"))
    first(lambda s: s.framing == "wide")
    first(lambda s: s.branch == "B" and s.camera.lower() not in CALM_CAMERAS)
    first(lambda s: s.branch in ("A", "B"))  # добираємо, якщо чогось не знайшлося
    for s in shots:
        if len(chosen) >= 3:
            break
        if s not in chosen:
            chosen.append(s)
    return chosen[:3]
