from pydantic import BaseModel, ConfigDict, Field


class SeriesIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    style_preset: str = "storybook_2d"
    audience_age: str = "4-7"
    default_aspect: str = "16:9"
    world_bible_md: str = ""


class SeriesOut(SeriesIn):
    model_config = ConfigDict(from_attributes=True)
    id: int


class SeriesPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    style_preset: str | None = None
    audience_age: str | None = None
    default_aspect: str | None = None
    world_bible_md: str | None = None


class CharacterIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    look_md: str = ""
    personality_md: str = ""


class CharacterPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    look_md: str | None = None
    personality_md: str | None = None


class CharacterOut(CharacterIn):
    model_config = ConfigDict(from_attributes=True)
    id: int
    series_id: int


class LocationIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description_md: str = ""


class LocationPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description_md: str | None = None


class LocationOut(LocationIn):
    model_config = ConfigDict(from_attributes=True)
    id: int
    series_id: int


class EpisodeIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    target_duration_s: int = 60
    aspect: str | None = None


class EpisodeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    series_id: int
    number: int
    title: str
    target_duration_s: int
    aspect: str


class StageOut(BaseModel):
    stage: str
    title: str
    status: str
    can_start: bool


# Spec 002: структура, яку LLM має повернути при розбивці сценарію на шоти
class ShotDraft(BaseModel):
    scene: int
    duration_s: float
    framing: str
    action: str
    camera: str = "locked-off"
    characters: list[str] = []
    dialogue: str = ""
    fixed_details: str = ""
    flex_details: str = ""


class ShotListOut(BaseModel):
    shots: list[ShotDraft]
