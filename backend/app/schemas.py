from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

HexColor = Annotated[str, Field(pattern=r"^#[0-9A-Fa-f]{6}$")]
SeriesFormat = Literal["episodes", "shorts"]


class SubtitleStyle(BaseModel):
    """FR-008-02: ASS-стиль субтитрів серіалу (порожні поля — типовий «великий» стиль)."""

    font: str | None = Field(default=None, max_length=80)
    size: int | None = Field(default=None, ge=24, le=160)
    bold: bool | None = None
    color: HexColor | None = None
    outline_color: HexColor | None = None
    outline: int | None = Field(default=None, ge=0, le=20)
    shadow: int | None = Field(default=None, ge=0, le=10)
    banner_color: HexColor | None = None
    banner_bg: HexColor | None = None
    banner_size: int | None = Field(default=None, ge=24, le=140)


class SeriesIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    style_preset: str = "storybook_2d"
    audience_age: str = "4-7"
    default_aspect: str = "16:9"
    world_bible_md: str = ""
    format: SeriesFormat = "episodes"  # US-008-03
    subtitle_style: dict = {}

    @field_validator("subtitle_style")
    @classmethod
    def _style(cls, v: dict) -> dict:
        return SubtitleStyle(**v).model_dump(exclude_none=True)


class SeriesOut(SeriesIn):
    model_config = ConfigDict(from_attributes=True)
    id: int


class SeriesPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    style_preset: str | None = None
    audience_age: str | None = None
    default_aspect: str | None = None
    world_bible_md: str | None = None
    format: SeriesFormat | None = None
    subtitle_style: dict | None = None

    @field_validator("subtitle_style")
    @classmethod
    def _style(cls, v: dict | None) -> dict | None:
        return None if v is None else SubtitleStyle(**v).model_dump(exclude_none=True)


class CharacterIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    look_md: str = ""
    personality_md: str = ""
    palette: list[HexColor] = Field(default=[], max_length=12)  # FR-004-02


class CharacterPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    look_md: str | None = None
    personality_md: str | None = None
    palette: list[HexColor] | None = Field(default=None, max_length=12)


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
    location: str = ""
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


# FR-002-06: вікова перевірка сценарію (лише попередження)
class AgeCheckOut(BaseModel):
    ok: bool
    warnings: list[str] = []


# --- Spec 002: сценарій і таблиця шотів ------------------------------------------

class IdeaIn(BaseModel):
    idea: str = Field(min_length=3, max_length=4000)


class ScriptVersionIn(BaseModel):
    text_md: str = Field(min_length=1)


class ScriptVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    episode_id: int
    text_md: str
    source: str
    idea: str
    age_check: AgeCheckOut | None
    created_at: datetime


class ScriptDiffOut(BaseModel):
    a: int
    b: int
    diff: str


class ShotlistGenerateIn(BaseModel):
    script_version_id: int | None = None


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    kind: str
    status: str
    progress: float
    error: str
    result: dict
    episode_id: int | None


class ShotFields(BaseModel):
    duration_s: float | None = Field(default=None, gt=0, le=60)
    framing: str | None = None
    action: str | None = None
    camera: str | None = None
    dialogue: str | None = None
    fixed_details: str | None = None
    flex_details: str | None = None
    branch: Literal["A", "B", "C"] | None = None
    provider_hint: str | None = None
    status: str | None = None
    character_ids: list[int] | None = None


class ShotOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    code: str
    order: int
    scene_id: int | None
    duration_s: float
    framing: str
    action: str
    camera: str
    dialogue: str
    fixed_details: str
    flex_details: str
    branch: str
    provider_hint: str
    status: str
    character_ids: list[int] = []


class SceneOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    number: int
    location_id: int | None
    summary: str


class EstimateOut(BaseModel):
    total_duration_s: float
    paid_duration_s: float
    by_branch_s: dict[str, float]
    price_per_s: float
    take_multiplier: float
    estimated_cost_usd: float


class ShotTableOut(BaseModel):
    scenes: list[SceneOut]
    shots: list[ShotOut]
    estimate: EstimateOut


class ReorderIn(BaseModel):
    shot_ids: list[int]


# --- Spec 003: озвучка ---------------------------------------------------------------

TTSName = Literal["fake", "elevenlabs", "upload"]


class VoiceCastIn(BaseModel):
    provider: TTSName = "fake"
    voice_id: str = Field(default="", max_length=100)
    settings: dict = {}


class VoiceCastOut(BaseModel):
    character_id: int
    character_name: str
    provider: str | None  # None — голос за замовчуванням
    voice_id: str
    settings: dict


class LineIn(BaseModel):
    character_id: int | None = None
    text: str = Field(min_length=1, max_length=2000)
    emotion: str = Field(default="", max_length=50)


class LinePatch(BaseModel):
    character_id: int | None = None
    text: str | None = Field(default=None, min_length=1, max_length=2000)
    emotion: str | None = Field(default=None, max_length=50)
    order: int | None = None

    @field_validator("character_id", mode="before")
    @classmethod
    def _empty_is_narrator(cls, v):  # HTML-форма надсилає "" для «Оповідача»
        return None if v == "" else v


class ClipOut(BaseModel):
    id: int
    take: int
    selected: bool
    duration_s: float
    provider: str
    commercial_ok: bool


class LineOut(BaseModel):
    id: int
    shot_id: int
    shot_code: str
    character_id: int | None
    text: str
    emotion: str
    order: int
    duration_s: float | None
    clips: list[ClipOut]


class SynthesizeIn(BaseModel):
    only_missing: bool = False


class NormalizeIn(BaseModel):
    text: str
    emotion: str = ""


class NormalizeOut(BaseModel):
    text: str
    warnings: list[str]


# --- Spec 004: біблія асетів ---------------------------------------------------------

class RefOut(BaseModel):
    id: int
    character_id: int | None
    location_id: int | None
    angle: str
    background: str
    approved: bool
    source: str
    provider: str
    model: str
    commercial_ok: bool


class RefPatch(BaseModel):
    approved: bool | None = None
    angle: str | None = Field(default=None, max_length=50)
    background: str | None = Field(default=None, max_length=100)


class PortraitIn(BaseModel):
    variants: int = Field(default=4, ge=1, le=8)


class TurnaroundIn(BaseModel):
    base_ref_id: int
    count: int = Field(default=10, ge=1, le=20)


class DatasetCheckOut(BaseModel):
    approved: int
    warnings: list[str]


class ImageModelsOut(BaseModel):
    provider: str
    models: list[dict]


# --- Spec 005: сторіборд і аніматик -------------------------------------------------

class FrameOut(BaseModel):
    id: int
    shot_id: int
    variant: int
    selected: bool
    edit_of: int | None
    instruction: str
    provider: str
    commercial_ok: bool


class FramesIn(BaseModel):
    shot_ids: list[int] | None = None
    variants: int = Field(default=3, ge=1, le=4)


class EditIn(BaseModel):
    instruction: str = Field(min_length=3, max_length=500)


class RenderIn(BaseModel):
    music_asset_id: int | None = None


class RenderOut(BaseModel):
    id: int
    kind: str
    duration_s: float
    created_at: datetime | None
    warnings: list[str]
    final_ready: list[int]


class AnimaticStatusOut(BaseModel):
    can_approve: bool
    problem: str | None
    render: RenderOut | None


# --- Spec 010: бюджет, журнал, ліцензії ---------------------------------------------

class LimitsIn(BaseModel):
    monthly_limit_usd: float = Field(ge=0, le=100_000)
    episode_limit_usd: float = Field(ge=0, le=100_000)


class ProviderAccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    provider: str
    title: str
    kind: str
    plan: str
    commercial_ok: bool
    territory_restrictions: list[str]
    notes: str


class ProviderAccountPatch(BaseModel):
    plan: str | None = Field(default=None, max_length=50)
    commercial_ok: bool | None = None
    territory_restrictions: list[Annotated[str, Field(max_length=10)]] | None = None
    notes: str | None = None


class LicenseIssueOut(BaseModel):
    asset_id: int
    kind: str
    provider: str
    model: str
    license: str
    shot_code: str
    severity: Literal["error", "warning"]
    reason: str


class LicenseCheckOut(BaseModel):
    ok: bool
    errors: int
    warnings: int
    issues: list[LicenseIssueOut]


# --- Spec 006: генерація руху -----------------------------------------------------------

class GenerateIn(BaseModel):
    shot_ids: list[int] | None = None
    models: list[str] | None = Field(default=None, max_length=3)
    takes: int = Field(default=1, ge=1, le=4)
    chain: bool = False  # FR-006-03
    native_audio: bool = False  # FR-006-02
    seed: int | None = None


class TestRunIn(BaseModel):
    models: list[str] = Field(min_length=1, max_length=3)


class TakeOut(BaseModel):
    id: int
    shot_id: int
    shot_code: str
    branch: str
    provider: str
    model: str
    status: str
    duration_s: float
    cost_usd: float
    seed: int | None
    test_run: bool
    error: str
    params: dict


class VideoModelOut(BaseModel):
    key: str
    title: str
    usd_per_s: float
    license: str
    commercial_ok: bool


class ForecastOut(BaseModel):
    estimate_usd: float
    take_multiplier: float
    expected_usd: float
    shots: int
    stability: dict[str, list[str]]


# --- Spec 007: монтаж ---------------------------------------------------------------------

class TimelineClipOut(BaseModel):
    shot_id: int | None
    code: str
    kind: str  # take | animatic | gap | intro | outro | endcard
    take_id: int | None
    asset_id: int | None
    start_s: float
    duration_s: float
    in_s: float
    out_s: float
    media_duration_s: float | None
    name: str
    sfx: dict | None = None


class TimelineOut(BaseModel):
    duration_s: float
    body_start_s: float
    body_end_s: float
    clips: list[TimelineClipOut]
    audio: list[dict]
    subtitles: int
    warnings: list[str]
    music: dict | None
    render: dict


class ClipTrimIn(BaseModel):
    in_s: float = Field(default=0.0, ge=0)
    out_s: float | None = Field(default=None, gt=0)


class MoveIn(BaseModel):
    direction: Literal["up", "down"]


class MusicIn(BaseModel):
    asset_id: int
    volume: float = Field(default=0.25, ge=0, le=1.5)


class MusicGenerateIn(BaseModel):
    prompt: str = Field(min_length=3, max_length=500)
    duration_s: float | None = Field(default=None, ge=5, le=240)
    instrumental: bool = True
    seed: int | None = None


class SfxGenerateIn(BaseModel):
    prompt: str = Field(default="", max_length=500)


class VolumeIn(BaseModel):
    volume: float = Field(ge=0, le=1.5)


class PostIn(BaseModel):
    take_ids: list[int] | None = None
    upscale: Literal["ffmpeg", "fal"] | None = None
    interpolate: Literal["ffmpeg", "fal"] | None = None
    factor: int = Field(default=2, ge=2, le=4)
    deflicker: bool = True


class RenderSettingsIn(BaseModel):
    grain: int = Field(default=4, ge=0, le=20)
    lut: bool = True


class FinalStatusOut(BaseModel):
    can_approve: bool
    problem: str | None
    render: RenderOut | None
    export: RenderOut | None


class TemplateOut(BaseModel):
    kind: str
    asset_id: int
    duration_s: float
    has_audio: bool
    filename: str


# --- Spec 008: Shorts -------------------------------------------------------------------------

class CropKey(BaseModel):
    t: float = Field(ge=0)  # секунди від початку Short
    x: float = Field(ge=0, le=1)  # центр рамки 9:16 по ширині кадру


class ShortIn(BaseModel):
    title: str = Field(default="", max_length=200)
    start_s: float = Field(ge=0)
    end_s: float = Field(gt=0)


class ShortPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    start_s: float | None = Field(default=None, ge=0)
    end_s: float | None = Field(default=None, gt=0)
    crop: list[CropKey] | None = Field(default=None, max_length=50)
    subtitles: bool | None = None
    endcard_text: str | None = Field(default=None, max_length=200)
    endcard_s: float | None = Field(default=None, ge=0, le=10)
    related_video: str | None = Field(default=None, max_length=200)  # FR-008-03


class ShortOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    episode_id: int
    title: str
    start_s: float
    end_s: float
    duration_s: float
    crop: list[dict]
    subtitles: bool
    endcard_text: str
    endcard_s: float
    related_episode_id: int | None
    related_video: str
    source: str
    score: float
    reason: str
    asset_id: int | None
    status: str  # not_rendered | fresh | stale
    rendered: dict


class ShortsOut(BaseModel):
    shorts: list[ShortOut]
    final_render_id: int | None
    final_asset_id: int | None
    final_duration_s: float
    final_aspect: str
    min_s: float
    max_s: float
    series_format: str
    can_approve: bool
    problem: str | None


class FavoriteIn(BaseModel):
    favorite: bool = True


# --- Spec 009: публікація ---------------------------------------------------------------------

class PublishAccountOut(BaseModel):
    provider: str
    connected: bool
    channel_id: str
    channel_title: str
    connected_at: datetime | None
    real: bool  # справжній YouTube (є ключі) чи тестовий канал


class PublicationIn(BaseModel):
    short_id: int | None = None


class PublicationPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=10000)
    tags: list[str] | None = Field(default=None, max_length=60)
    language: str | None = Field(default=None, max_length=10)
    category_id: str | None = Field(default=None, max_length=10)
    made_for_kids: bool | None = None  # FR-009-02: явний вибір
    synthetic: bool | None = None  # FR-009-03
    privacy: Literal["private", "unlisted", "public"] | None = None
    publish_at: datetime | None = None  # FR-009-05 (з часовим поясом або PUBLISH_TIMEZONE)
    clear_publish_at: bool = False
    playlist_id: str | None = Field(default=None, max_length=100)


class PublicationOut(BaseModel):
    id: int
    episode_id: int
    short_id: int | None
    provider: str
    title: str
    description: str
    tags: list[str]
    language: str
    category_id: str
    made_for_kids: bool | None
    synthetic: bool | None
    synthetic_hint: str
    synthetic_suggested: bool
    privacy: str
    publish_at: datetime | None
    publish_at_local: str
    playlist_id: str
    thumbnail_asset_id: int | None
    thumbnail_source: str
    status: str
    progress: float
    video_id: str
    url: str
    remote: dict
    error: str
    problems: list[str]


class QuotaOut(BaseModel):
    day: str
    provider: str
    units: int
    units_limit: int
    uploads: int
    uploads_limit: int
    by_method: dict[str, int]


class ThumbFrameIn(BaseModel):
    at_s: float = Field(default=1.0, ge=0)


class ThumbGenerateIn(BaseModel):
    prompt: str = Field(default="", max_length=500)
