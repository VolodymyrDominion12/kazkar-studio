"""Чиста логіка таблиці шотів (spec 002): коди, гілки, хронометраж, кошторис."""

from collections.abc import Iterable

from app.schemas import ShotDraft

# Плани, які можна зробити паралаксом / наїздом без генерації відео (гілка C, принцип P5)
CALM_CAMERAS = {"locked-off", "static", "slow push-in", "push-in", "slow pull-out", "pull-out",
                "zoom", "slow zoom"}

TAKE_MULTIPLIER = 2.0  # множник дублів за замовчуванням (Storyboard-First, CONCEPT §8)
DURATION_TOLERANCE = 0.10  # AC-002-01: ±10%


def shot_code(scene: int, shot_no: int) -> str:
    """FR-002-04: незмінний код шоту."""
    return f"S{scene:02d}_SH{shot_no:02d}"


def suggest_branch(dialogue: str, camera: str) -> str:
    """FR-002-05: репліка в кадрі → A; рух камери → B; інакше → C."""
    if dialogue.strip():
        return "A"
    if camera.strip().lower() not in CALM_CAMERAS:
        return "B"
    return "C"


def _round_half(x: float) -> float:
    return max(1.0, round(x * 2) / 2)


def fit_durations(durations: list[float], target_s: float) -> list[float]:
    """AC-002-01: якщо сума поза ±10% від цілі — пропорційно масштабуємо (крок 0.5 с)."""
    total = sum(durations)
    if not durations or total <= 0 or target_s <= 0:
        return list(durations)
    if abs(total - target_s) <= target_s * DURATION_TOLERANCE:
        return list(durations)
    k = target_s / total
    return [_round_half(d * k) for d in durations]


def fit_shots(drafts: list[ShotDraft], target_s: float) -> list[ShotDraft]:
    fitted = fit_durations([d.duration_s for d in drafts], target_s)
    return [d.model_copy(update={"duration_s": f}) for d, f in zip(drafts, fitted, strict=True)]


def estimate(shots: Iterable[tuple[float, str]], price_per_s: float,
             multiplier: float = TAKE_MULTIPLIER) -> dict:
    """US-002-04: хронометраж і попередня вартість. shots = [(duration_s, branch), ...].

    Гілка C не потребує відеогенерації, тому коштує $0.
    """
    shots = list(shots)
    total = sum(d for d, _ in shots)
    paid = sum(d for d, b in shots if b in ("A", "B"))
    by_branch = {b: sum(d for d, br in shots if br == b) for b in ("A", "B", "C")}
    return {
        "total_duration_s": round(total, 2),
        "paid_duration_s": round(paid, 2),
        "by_branch_s": {k: round(v, 2) for k, v in by_branch.items()},
        "price_per_s": price_per_s,
        "take_multiplier": multiplier,
        "estimated_cost_usd": round(paid * price_per_s * multiplier, 2),
    }
