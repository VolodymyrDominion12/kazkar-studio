"""Spec 002: чиста логіка — промпти, коди, гілки, хронометраж, кошторис."""

import pytest

from app.pipeline.stages import Stage, Status, initial_statuses, touch
from app.schemas import ShotDraft
from app.script import prompts
from app.script.shotlist import estimate, fit_durations, fit_shots, shot_code, suggest_branch

CTX = prompts.SeriesContext(
    title="Пригоди Їжачка", style_preset="claymation", audience_age="0-3",
    world_bible_md="Ліс біля річки, вічна осінь.",
    characters=[("Їжачок", "колючий, добрий")], locations=[("Нора під дубом", "")],
)


def test_script_prompt_has_style_age_and_rules():  # FR-002-02
    p = prompts.script_system(CTX, 60)
    assert "пластилін" in p
    assert "0–3" in p
    assert "Менше діалогів, більше дії" in p
    assert "1 суб'єкт + 1 дія + 1 рух камери + 1 атмосферна деталь" in p
    assert "60 с" in p
    assert "Ліс біля річки" in p and "Їжачок" in p and "Нора під дубом" in p


def test_shotlist_prompt_has_target_and_stability_rule():  # FR-002-02
    p = prompts.shotlist_system(CTX, 90)
    assert "90 с" in p and "±10%" in p
    assert "1 суб'єкт + 1 дія" in p


def test_prompts_are_stable():  # однаковий вхід → однаковий промпт (кеш)
    assert prompts.script_system(CTX, 60) == prompts.script_system(CTX, 60)


def test_shot_code_format():  # FR-002-04
    assert shot_code(1, 3) == "S01_SH03"
    assert shot_code(12, 105) == "S12_SH105"


@pytest.mark.parametrize(("dialogue", "camera", "branch"), [
    ("Ой, вже ранок!", "locked-off", "A"),
    ("Привіт", "tracking", "A"),
    ("", "gentle pan", "B"),
    ("", "Orbit", "B"),
    ("", "slow push-in", "C"),
    ("", "locked-off", "C"),
    ("   ", "static", "C"),
])
def test_suggest_branch(dialogue, camera, branch):  # FR-002-05
    assert suggest_branch(dialogue, camera) == branch


def test_fit_durations_scales_to_target():  # AC-002-01
    fitted = fit_durations([5, 6, 4], 60)
    assert abs(sum(fitted) - 60) <= 6
    assert all(d * 2 == int(d * 2) for d in fitted)  # крок 0.5 с


def test_fit_durations_keeps_values_within_tolerance():
    assert fit_durations([20, 20, 25], 60) == [20, 20, 25]  # 65 — у межах ±10%


def test_fit_durations_edge_cases():
    assert fit_durations([], 60) == []
    assert fit_durations([0, 0], 60) == [0, 0]
    assert min(fit_durations([0.1, 30], 10)) >= 1.0


def test_fit_shots_keeps_other_fields():
    d = ShotDraft(scene=1, duration_s=5, framing="wide", action="біжить")
    [out] = fit_shots([d], 20)
    assert out.duration_s == 20 and out.action == "біжить"


def test_estimate_branch_c_is_free():  # US-002-04
    e = estimate([(5, "A"), (6, "B"), (10, "C")], price_per_s=0.1)
    assert e["total_duration_s"] == 21
    assert e["paid_duration_s"] == 11
    assert e["estimated_cost_usd"] == pytest.approx(11 * 0.1 * 2.0)
    assert e["by_branch_s"] == {"A": 5, "B": 6, "C": 10}


def test_touch_stage():
    st = initial_statuses()
    assert touch(Stage.SCRIPT, st)[Stage.SCRIPT] == Status.DRAFT
    st = {**st, Stage.WORLD: Status.APPROVED, Stage.SCRIPT: Status.APPROVED,
          Stage.SHOTLIST: Status.APPROVED}
    after = touch(Stage.SCRIPT, st)
    assert after[Stage.SCRIPT] == Status.DRAFT and after[Stage.SHOTLIST] == Status.REVIEW
    review = {**st, Stage.SCRIPT: Status.REVIEW}
    assert touch(Stage.SCRIPT, review)[Stage.SCRIPT] == Status.REVIEW
