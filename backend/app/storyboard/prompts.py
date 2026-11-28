"""Промпт ключового кадру (FR-005-01) і точкової правки (US-005-02)."""

from dataclasses import dataclass

from app.assets.prompts import NEGATIVE, CharacterSpec, style

FRAMING_EN = {
    "wide": "wide shot", "medium": "medium shot", "close-up": "close-up shot",
    "extreme close-up": "extreme close-up shot",
}


@dataclass
class ShotSpec:
    code: str
    framing: str
    action: str
    camera: str
    fixed_details: str = ""
    flex_details: str = ""
    location: str = ""


def frame_prompt(style_preset: str, shot: ShotSpec, characters: list[CharacterSpec]) -> str:
    """Стильовий префікс + фіксовані деталі героїв + дія шоту (+ негатив окремо: NEGATIVE)."""
    parts = [f"{style(style_preset)}.",
             f"{FRAMING_EN.get(shot.framing, shot.framing)}, single key frame for animation."]
    for c in characters:
        details = "; ".join(x for x in (
            c.look_md.strip(),
            f"palette {', '.join(c.palette)}" if c.palette else "",
        ) if x)
        parts.append(f"«{c.name}» (identical to reference images{': ' + details if details else ''}).")
    parts.append(f"Action: {shot.action.strip()}." if shot.action.strip() else "")
    if shot.location:
        parts.append(f"Location: «{shot.location}», matching its reference images.")
    if shot.fixed_details.strip():
        parts.append(f"Must keep: {shot.fixed_details.strip()}.")
    if shot.flex_details.strip():
        parts.append(f"Can vary: {shot.flex_details.strip()}.")
    parts.append(f"Composition suitable for camera move: {shot.camera}.")
    return " ".join(p for p in parts if p)


def edit_prompt(instruction: str) -> str:
    return (f"Edit this image: {instruction.strip()}. Keep everything else identical: "
            "characters, style, composition, colors and lighting.")


__all__ = ["NEGATIVE", "ShotSpec", "edit_prompt", "frame_prompt"]
