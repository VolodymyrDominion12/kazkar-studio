"""Машина етапів серії (spec 001). Чиста логіка без БД, тому її легко тестувати."""

from enum import StrEnum


class Stage(StrEnum):
    WORLD = "world"
    SCRIPT = "script"
    SHOTLIST = "shotlist"
    VOICE = "voice"
    ASSETS = "assets"
    STORYBOARD = "storyboard"
    ANIMATIC = "animatic"
    GENERATION = "generation"
    ASSEMBLY = "assembly"
    SHORTS = "shorts"
    PUBLISH = "publish"


class Status(StrEnum):
    NOT_STARTED = "not_started"
    DRAFT = "draft"
    REVIEW = "review"
    APPROVED = "approved"


ORDER: list[Stage] = list(Stage)
OPTIONAL: set[Stage] = {Stage.SHORTS}

STAGE_TITLES_UA: dict[Stage, str] = {
    Stage.WORLD: "Світ і стиль",
    Stage.SCRIPT: "Сценарій",
    Stage.SHOTLIST: "Таблиця шотів",
    Stage.VOICE: "Озвучка",
    Stage.ASSETS: "Біблія асетів",
    Stage.STORYBOARD: "Сторіборд",
    Stage.ANIMATIC: "Аніматик (шлюз)",
    Stage.GENERATION: "Генерація руху",
    Stage.ASSEMBLY: "Монтаж",
    Stage.SHORTS: "Shorts",
    Stage.PUBLISH: "Публікація",
}


class GateError(Exception):
    """Етап не можна почати чи затвердити (FR-001-03)."""


def required_before(stage: Stage) -> list[Stage]:
    idx = ORDER.index(stage)
    return [s for s in ORDER[:idx] if s not in OPTIONAL]


def can_start(stage: Stage, statuses: dict[Stage, Status]) -> bool:
    """FR-001-05: єдина точка перевірки шлюзів."""
    return all(statuses.get(s) == Status.APPROVED for s in required_before(stage))


def approve(stage: Stage, statuses: dict[Stage, Status]) -> dict[Stage, Status]:
    if not can_start(stage, statuses):
        missing = [
            STAGE_TITLES_UA[s]
            for s in required_before(stage)
            if statuses.get(s) != Status.APPROVED
        ]
        raise GateError("Спершу затвердіть: " + ", ".join(missing))
    new = dict(statuses)
    new[stage] = Status.APPROVED
    return new


def reopen(stage: Stage, statuses: dict[Stage, Status]) -> dict[Stage, Status]:
    """FR-001-04: повернення етапу в draft переводить наступні затверджені етапи в review."""
    new = dict(statuses)
    new[stage] = Status.DRAFT
    for s in ORDER[ORDER.index(stage) + 1 :]:
        if new.get(s) == Status.APPROVED:
            new[s] = Status.REVIEW
    return new


def initial_statuses() -> dict[Stage, Status]:
    return {s: Status.NOT_STARTED for s in ORDER}


def touch(stage: Stage, statuses: dict[Stage, Status]) -> dict[Stage, Status]:
    """Дані етапу змінились: not_started → draft; approved → reopen (FR-001-04)."""
    current = statuses.get(stage)
    if current == Status.APPROVED:
        return reopen(stage, statuses)
    if current in (None, Status.NOT_STARTED):
        return {**statuses, stage: Status.DRAFT}
    return dict(statuses)
