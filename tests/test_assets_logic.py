"""Spec 004: промпти зображень і перевірка датасету LoRA (FR-004-03)."""

from app.assets import prompts
from app.assets.service import sniff_image
from app.providers.fake import png

HEDGE = prompts.CharacterSpec("Їжачок", look_md="руда шапочка, синій шарф",
                              personality_md="допитливий", palette=("#C0392B", "#2E86C1"))


def test_portrait_prompt():  # US-004-01
    p = prompts.portrait_prompt("claymation", HEDGE)
    assert p.startswith("claymation stop-motion style")
    assert "Їжачок" in p and "руда шапочка, синій шарф" in p
    assert "#C0392B, #2E86C1" in p and "plain light background" in p


def test_angle_prompt_keeps_identity():  # US-004-02
    p = prompts.angle_prompt("storybook_2d", HEDGE, prompts.ANGLES[3])
    assert "back view" in p and "Keep identical: руда шапочка" in p and "Same outfit" in p


def test_turnaround_bounds():
    assert prompts.TURNAROUND_DEFAULT == 10 and prompts.TURNAROUND_MAX == 20
    assert len(set(prompts.ANGLES)) == 20


def test_location_prompt_has_no_characters():
    p = prompts.location_prompt("cutout", "Нора під дубом", "тепле світло", 0)
    assert "no characters" in p and "Нора під дубом" in p and "тепле світло" in p


def test_unknown_style_passthrough():
    assert prompts.style("pixel art") == "pixel art"


def test_dataset_warnings():  # FR-004-03
    few = prompts.dataset_warnings([("a", "ліс")] * 3)
    assert any("щонайменше 15" in w for w in few)
    assert any("«ліс» зустрічається 3 рази" in w for w in few)
    ok = [(f"a{i}", f"фон {i // 2}") for i in range(16)]  # по 2 на фон
    assert prompts.dataset_warnings(ok) == []


def test_fake_png_is_valid():
    data = png(16, 9, seed=3)
    assert sniff_image(data) == "image/png"
    assert data[16:24] == (16).to_bytes(4, "big") + (9).to_bytes(4, "big")
    assert png(16, 9, 3) == data and png(16, 9, 4) != data


def test_sniff_image():
    assert sniff_image(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert sniff_image(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert sniff_image(b"GIF89a") is None
