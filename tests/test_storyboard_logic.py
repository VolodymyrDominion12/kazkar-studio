"""FR-005-01: промпт кадру; US-005-02: промпт правки."""

from app.assets.prompts import CharacterSpec
from app.storyboard.prompts import ShotSpec, edit_prompt, frame_prompt

SHOT = ShotSpec(code="S01_SH02", framing="close-up", action="Їжачок позіхає",
                camera="locked-off", fixed_details="руда шапочка", flex_details="фон",
                location="Нора під дубом")


def test_frame_prompt_structure():
    p = frame_prompt("storybook_2d", SHOT, [CharacterSpec("Їжачок", "колючки", "", ("#C0392B",))])
    assert p.startswith("children's storybook 2D illustration")  # стильовий префікс
    assert "close-up shot" in p
    assert "«Їжачок» (identical to reference images: колючки; palette #C0392B)" in p
    assert "Action: Їжачок позіхає." in p
    assert "Location: «Нора під дубом»" in p
    assert "Must keep: руда шапочка." in p and "Can vary: фон." in p
    assert p.index("storybook") < p.index("Їжачок") < p.index("Action")


def test_frame_prompt_without_characters_or_location():
    p = frame_prompt("anime", ShotSpec("S01_SH01", "wide", "Схід сонця над лісом", "slow push-in"),
                     [])
    assert "Location" not in p and "identical" not in p and "slow push-in" in p


def test_edit_prompt():
    p = edit_prompt("  прибери чашку ")
    assert p.startswith("Edit this image: прибери чашку.") and "Keep everything else identical" in p
