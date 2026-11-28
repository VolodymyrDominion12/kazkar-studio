"""Тести spec 001 (AC-001-01..03): чиста логіка, БД не потрібна."""

import pytest

from app.pipeline.stages import (
    ORDER,
    GateError,
    Stage,
    Status,
    approve,
    can_start,
    initial_statuses,
    reopen,
)


def approved_until(stage: Stage) -> dict:
    st = initial_statuses()
    for s in ORDER[: ORDER.index(stage)]:
        st[s] = Status.APPROVED
    return st


def test_generation_blocked_without_animatic():  # AC-001-01
    st = approved_until(Stage.ANIMATIC)
    st[Stage.ANIMATIC] = Status.DRAFT
    with pytest.raises(GateError, match="Аніматик"):
        approve(Stage.GENERATION, st)


def test_animatic_approval_opens_generation():  # AC-001-02
    st = approve(Stage.ANIMATIC, approved_until(Stage.ANIMATIC))
    assert can_start(Stage.GENERATION, st)


def test_reopen_script_sends_downstream_to_review():  # AC-001-03
    st = approved_until(Stage.GENERATION)
    st = reopen(Stage.SCRIPT, st)
    assert st[Stage.SCRIPT] == Status.DRAFT
    assert st[Stage.STORYBOARD] == Status.REVIEW
    assert st[Stage.WORLD] == Status.APPROVED


def test_shorts_optional_for_publish():
    st = approved_until(Stage.SHORTS)
    assert can_start(Stage.PUBLISH, st)
