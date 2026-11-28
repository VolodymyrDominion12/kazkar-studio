"""FR-006-07: формула стабільності; US-006-01: вибір трьох шотів; промпт руху."""

import pytest

from app.generation.prompts import MotionShot, motion_prompt, pick_three, stability_warnings


@pytest.mark.parametrize(("action", "camera", "n"), [
    ("Їжачок позіхає", "locked-off", 0),
    ("Їжачок вибігає з нори", "gentle pan", 0),
    ("Їжачок біжить і стрибає через пеньок", "locked-off", 1),
    ("Сова злітає, а потім кружляє", "slow push-in", 1),
    ("Їжачок біжить", "fast orbit 360", 1),
    ("Лис біжить і стрибає", "whip pan", 2),
])
def test_stability_warnings(action, camera, n):
    assert len(stability_warnings(action, camera)) == n


def S(code, framing, branch="B", camera="locked-off"):
    return MotionShot(code, framing, "дія", camera, branch, 5)


def test_pick_three_close_wide_dynamic():
    shots = [S("S01_SH01", "medium"), S("S01_SH02", "wide", "C", "slow push-in"),
             S("S01_SH03", "close-up", "A"), S("S01_SH04", "medium", "B", "tracking"),
             S("S01_SH05", "wide")]
    assert [s.code for s in pick_three(shots)] == ["S01_SH03", "S01_SH02", "S01_SH04"]


def test_pick_three_fills_up_and_handles_short_lists():
    assert [s.code for s in pick_three([S("A", "medium"), S("B", "medium")])] == ["A", "B"]
    assert len(pick_three([S(str(i), "medium") for i in range(6)])) == 3


def test_motion_prompt_has_one_action_and_personality():
    p = motion_prompt("anime", MotionShot("S01_SH01", "wide", "Їжачок біжить", "gentle pan", "B", 4),
                      [("Їжачок", "швидко й підстрибом"), ("Сова", "")])
    assert p.startswith("anime style") and "Їжачок біжить." in p and "Camera: gentle pan." in p
    assert "«Їжачок» moves швидко й підстрибом." in p and "Сова" not in p
