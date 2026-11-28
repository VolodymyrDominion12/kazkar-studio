"""ORM-моделі MVP-0/MVP-1 (specs 001, 002, 010). Решта сутностей додається за специфікаціями."""

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class Series(Base):
    __tablename__ = "series"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    style_preset: Mapped[str] = mapped_column(String(50), default="storybook_2d")
    audience_age: Mapped[str] = mapped_column(String(10), default="4-7")
    default_aspect: Mapped[str] = mapped_column(String(5), default="16:9")
    world_bible_md: Mapped[str] = mapped_column(Text, default="")
    # spec 008: episodes — звичайні серії; shorts — серіал «тільки Shorts» (усе одразу 9:16)
    format: Mapped[str] = mapped_column(String(10), default="episodes")
    subtitle_style: Mapped[dict] = mapped_column(JSON, default=dict)  # FR-008-02: ASS-стиль
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    episodes: Mapped[list["Episode"]] = relationship(
        back_populates="series", cascade="all, delete-orphan", order_by="Episode.number"
    )
    characters: Mapped[list["Character"]] = relationship(
        back_populates="series", cascade="all, delete-orphan", order_by="Character.id"
    )
    locations: Mapped[list["Location"]] = relationship(
        back_populates="series", cascade="all, delete-orphan", order_by="Location.id"
    )


class Episode(Base):
    __tablename__ = "episodes"
    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"))
    number: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(200))
    target_duration_s: Mapped[int] = mapped_column(Integer, default=60)
    aspect: Mapped[str] = mapped_column(String(5), default="16:9")

    series: Mapped[Series] = relationship(back_populates="episodes")
    stages: Mapped[list["StageStatus"]] = relationship(
        back_populates="episode", cascade="all, delete-orphan"
    )
    shots: Mapped[list["Shot"]] = relationship(
        back_populates="episode", cascade="all, delete-orphan", order_by="Shot.order"
    )
    scenes: Mapped[list["Scene"]] = relationship(
        back_populates="episode", cascade="all, delete-orphan", order_by="Scene.number"
    )
    script_versions: Mapped[list["ScriptVersion"]] = relationship(
        back_populates="episode", cascade="all, delete-orphan", order_by="ScriptVersion.id"
    )


class StageStatus(Base):
    __tablename__ = "stage_statuses"
    episode_id: Mapped[int] = mapped_column(
        ForeignKey("episodes.id", ondelete="CASCADE"), primary_key=True
    )
    stage: Mapped[str] = mapped_column(String(20), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), default="not_started")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")

    episode: Mapped[Episode] = relationship(back_populates="stages")


class Character(Base):
    __tablename__ = "characters"
    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    look_md: Mapped[str] = mapped_column(Text, default="")          # фіксовані деталі
    personality_md: Mapped[str] = mapped_column(Text, default="")   # характер і манера руху
    palette: Mapped[list] = mapped_column(JSON, default=list)  # FR-004-02: HEX-кольори

    series: Mapped[Series] = relationship(back_populates="characters")


class Location(Base):
    """FR-001-01: локація серіалу (ліс, нора Їжачка...)."""

    __tablename__ = "locations"
    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    description_md: Mapped[str] = mapped_column(Text, default="")  # фіксовані деталі, світло

    series: Mapped[Series] = relationship(back_populates="locations")


class ScriptVersion(Base):
    """FR-002-03: кожне збереження сценарію — нова версія."""

    __tablename__ = "script_versions"
    id: Mapped[int] = mapped_column(primary_key=True)
    episode_id: Mapped[int] = mapped_column(ForeignKey("episodes.id", ondelete="CASCADE"))
    text_md: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(10), default="human")  # human | llm
    idea: Mapped[str] = mapped_column(Text, default="")  # для llm: з якої ідеї
    age_check: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # FR-002-06
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    episode: Mapped[Episode] = relationship(back_populates="script_versions")


class Scene(Base):
    __tablename__ = "scenes"
    id: Mapped[int] = mapped_column(primary_key=True)
    episode_id: Mapped[int] = mapped_column(ForeignKey("episodes.id", ondelete="CASCADE"))
    number: Mapped[int] = mapped_column(Integer)
    location_id: Mapped[int | None] = mapped_column(
        ForeignKey("locations.id", ondelete="SET NULL"), nullable=True
    )
    summary: Mapped[str] = mapped_column(Text, default="")
    shot_seq: Mapped[int] = mapped_column(Integer, default=0)  # FR-002-04: лише зростає

    episode: Mapped[Episode] = relationship(back_populates="scenes")
    shots: Mapped[list["Shot"]] = relationship(back_populates="scene", order_by="Shot.order")


shot_characters = Table(
    "shot_characters",
    Base.metadata,
    Column("shot_id", ForeignKey("shots.id", ondelete="CASCADE"), primary_key=True),
    Column("character_id", ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True),
)


class Shot(Base):
    __tablename__ = "shots"
    id: Mapped[int] = mapped_column(primary_key=True)
    episode_id: Mapped[int] = mapped_column(ForeignKey("episodes.id", ondelete="CASCADE"))
    scene_id: Mapped[int | None] = mapped_column(
        ForeignKey("scenes.id", ondelete="CASCADE"), nullable=True
    )
    code: Mapped[str] = mapped_column(String(20))  # S01_SH01, незмінний (FR-002-04)
    order: Mapped[int] = mapped_column(Integer)
    duration_s: Mapped[float] = mapped_column(Float, default=5.0)
    framing: Mapped[str] = mapped_column(String(30), default="medium")
    action: Mapped[str] = mapped_column(Text, default="")
    camera: Mapped[str] = mapped_column(String(50), default="locked-off")
    dialogue: Mapped[str] = mapped_column(Text, default="")
    fixed_details: Mapped[str] = mapped_column(Text, default="")
    flex_details: Mapped[str] = mapped_column(Text, default="")
    branch: Mapped[str] = mapped_column(String(1), default="C")  # A | B | C
    provider_hint: Mapped[str] = mapped_column(String(50), default="")
    status: Mapped[str] = mapped_column(String(20), default="draft")
    favorite: Mapped[bool] = mapped_column(Boolean, default=False)  # US-008-01: «улюблене»

    episode: Mapped[Episode] = relationship(back_populates="shots")
    scene: Mapped[Scene | None] = relationship(back_populates="shots")
    characters: Mapped[list["Character"]] = relationship(secondary=shot_characters)


class ReferenceImage(Base):
    """US-004-03: еталонний кадр героя або локації; approved → APPROVED_REFS."""

    __tablename__ = "reference_images"
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[int | None] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), nullable=True
    )
    location_id: Mapped[int | None] = mapped_column(
        ForeignKey("locations.id", ondelete="CASCADE"), nullable=True
    )
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"))
    angle: Mapped[str] = mapped_column(String(50), default="")  # front, 3/4 left, back…
    background: Mapped[str] = mapped_column(String(100), default="")  # для FR-004-03
    approved: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[str] = mapped_column(String(20), default="generated")  # generated | upload
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Frame(Base):
    """US-005-01: варіант ключового кадру шоту."""

    __tablename__ = "frames"
    id: Mapped[int] = mapped_column(primary_key=True)
    shot_id: Mapped[int] = mapped_column(ForeignKey("shots.id", ondelete="CASCADE"))
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"))
    variant: Mapped[int] = mapped_column(Integer, default=1)
    selected: Mapped[bool] = mapped_column(Boolean, default=False)
    edit_of: Mapped[int | None] = mapped_column(
        ForeignKey("frames.id", ondelete="SET NULL"), nullable=True
    )
    instruction: Mapped[str] = mapped_column(Text, default="")  # US-005-02: текст правки


class Take(Base):
    """Дубль руху шоту (spec 006). status: queued | running | done | failed | rejected | selected."""

    __tablename__ = "takes"
    id: Mapped[int] = mapped_column(primary_key=True)
    shot_id: Mapped[int] = mapped_column(ForeignKey("shots.id", ondelete="CASCADE"))
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"),
                                               nullable=True)
    branch: Mapped[str] = mapped_column(String(1), default="B")
    provider: Mapped[str] = mapped_column(String(50), default="")
    model: Mapped[str] = mapped_column(String(100), default="")
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"),
                                                 nullable=True)
    seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    test_run: Mapped[bool] = mapped_column(Boolean, default=False)  # US-006-01
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    # FR-007-02: результат постобробки (апскейл → інтерполяція → дефлікер), іде в монтаж
    post_asset_id: Mapped[int | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Timeline(Base):
    """FR-007-01: монтаж серії. data — редагований стан; otio — документ OpenTimelineIO."""

    __tablename__ = "timelines"
    episode_id: Mapped[int] = mapped_column(
        ForeignKey("episodes.id", ondelete="CASCADE"), primary_key=True)
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    otio: Mapped[dict] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


class SeriesTemplate(Base):
    """FR-007-05: інтро, аутро, кінцева заставка, LUT серіалу (по одному кожного виду)."""

    __tablename__ = "series_templates"
    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))  # intro | outro | endcard | lut
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"))
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    has_audio: Mapped[bool] = mapped_column(Boolean, default=False)
    filename: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("series_id", "kind", name="uq_series_templates_kind"),)


class Short(Base):
    """Spec 008: вертикальний фрагмент серії. start/end — у часі фінального рендера."""

    __tablename__ = "shorts"
    id: Mapped[int] = mapped_column(primary_key=True)
    episode_id: Mapped[int] = mapped_column(ForeignKey("episodes.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(200), default="")
    start_s: Mapped[float] = mapped_column(Float, default=0.0)
    end_s: Mapped[float] = mapped_column(Float, default=0.0)
    crop: Mapped[list] = mapped_column(JSON, default=list)  # FR-008-01: [{t, x}]
    subtitles: Mapped[bool] = mapped_column(Boolean, default=True)
    endcard_text: Mapped[str] = mapped_column(String(200), default="")
    endcard_s: Mapped[float] = mapped_column(Float, default=3.0)
    # FR-008-03: повна серія та її ролик на YouTube (relatedVideo)
    related_episode_id: Mapped[int | None] = mapped_column(
        ForeignKey("episodes.id", ondelete="SET NULL"), nullable=True)
    related_video: Mapped[str] = mapped_column(String(200), default="")
    source: Mapped[str] = mapped_column(String(20), default="manual")  # suggested|manual|whole
    score: Mapped[float] = mapped_column(Float, default=0.0)
    reason: Mapped[str] = mapped_column(Text, default="")
    asset_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id", ondelete="SET NULL"),
                                                 nullable=True)
    rendered: Mapped[dict] = mapped_column(JSON, default=dict)  # fingerprint, тривалість, LUFS
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Render(Base):
    """Рендер серії: animatic | final | short (FR-005-02)."""

    __tablename__ = "renders"
    id: Mapped[int] = mapped_column(primary_key=True)
    episode_id: Mapped[int] = mapped_column(ForeignKey("episodes.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20), default="animatic")
    asset_id: Mapped[int | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class VoiceCast(Base):
    """US-003-01: голос персонажа. provider: fake | elevenlabs | upload (мій запис)."""

    __tablename__ = "voice_casts"
    id: Mapped[int] = mapped_column(primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), unique=True
    )
    provider: Mapped[str] = mapped_column(String(30), default="fake")
    voice_id: Mapped[str] = mapped_column(String(100), default="")
    settings: Mapped[dict] = mapped_column(JSON, default=dict)


class Line(Base):
    """Репліка в шоті. character_id = None — оповідач."""

    __tablename__ = "lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    shot_id: Mapped[int] = mapped_column(ForeignKey("shots.id", ondelete="CASCADE"))
    character_id: Mapped[int | None] = mapped_column(
        ForeignKey("characters.id", ondelete="SET NULL"), nullable=True
    )
    text: Mapped[str] = mapped_column(Text)
    emotion: Mapped[str] = mapped_column(String(50), default="")
    order: Mapped[int] = mapped_column(Integer, default=0)
    duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)  # FR-003-02

    clips: Mapped[list["AudioClip"]] = relationship(
        back_populates="line", cascade="all, delete-orphan", order_by="AudioClip.take"
    )


class AudioClip(Base):
    __tablename__ = "audio_clips"
    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"))
    line_id: Mapped[int] = mapped_column(ForeignKey("lines.id", ondelete="CASCADE"))
    take: Mapped[int] = mapped_column(Integer, default=1)
    selected: Mapped[bool] = mapped_column(Boolean, default=False)
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)

    line: Mapped[Line] = relationship(back_populates="clips")
    asset: Mapped["Asset"] = relationship()


class Asset(Base):
    __tablename__ = "assets"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # image | audio | video | lora | other
    s3_key: Mapped[str] = mapped_column(String(500))
    mime: Mapped[str] = mapped_column(String(100), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Provenance(Base):
    """Spec 010: журнал походження: Shot ID → промпт → модель → seed → референси."""

    __tablename__ = "provenance"
    asset_id: Mapped[int] = mapped_column(
        ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True
    )
    provider: Mapped[str] = mapped_column(String(50))
    model: Mapped[str] = mapped_column(String(100))
    prompt: Mapped[str] = mapped_column(Text, default="")
    negative_prompt: Mapped[str] = mapped_column(Text, default="")
    seed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    ref_asset_ids: Mapped[list] = mapped_column(JSON, default=list)
    license: Mapped[str] = mapped_column(String(50), default="unknown")
    commercial_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    shot_id: Mapped[int | None] = mapped_column(
        ForeignKey("shots.id", ondelete="SET NULL"), nullable=True
    )
    plan: Mapped[str] = mapped_column(String(50), default="")  # FR-010-02: тариф
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CostEntry(Base):
    __tablename__ = "cost_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(50))
    amount_usd: Mapped[float] = mapped_column(Float)
    # SET NULL: облік витрат лишається навіть після видалення серії чи задачі
    episode_id: Mapped[int | None] = mapped_column(
        ForeignKey("episodes.id", ondelete="SET NULL"), nullable=True
    )
    job_id: Mapped[int | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), nullable=True
    )
    asset_id: Mapped[int | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Job(Base):
    """Конституція ст. 7: довга операція. Статуси: queued | running | done | failed."""

    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(20), default="queued")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[str] = mapped_column(Text, default="")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    episode_id: Mapped[int | None] = mapped_column(
        ForeignKey("episodes.id", ondelete="CASCADE"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProviderAccount(Base):
    """FR-010-06: тариф і ліцензійний статус сервісу (початкові дані — docs/PROVIDERS.md)."""

    __tablename__ = "provider_accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(50), unique=True)  # ключ у Provenance.provider
    title: Mapped[str] = mapped_column(String(100), default="")
    kind: Mapped[str] = mapped_column(String(20), default="")  # llm | tts | image | video | music
    plan: Mapped[str] = mapped_column(String(50), default="")
    commercial_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    territory_restrictions: Mapped[list] = mapped_column(JSON, default=list)
    notes: Mapped[str] = mapped_column(Text, default="")


class BudgetSettings(Base):
    """FR-010-04: ліміти витрат (один рядок, id=1)."""

    __tablename__ = "budget_settings"
    id: Mapped[int] = mapped_column(primary_key=True)
    monthly_limit_usd: Mapped[float] = mapped_column(Float, default=40.0)
    episode_limit_usd: Mapped[float] = mapped_column(Float, default=15.0)


class PublishAccount(Base):
    """US-009-01: підключений канал. Ст. 8: токени — у файлі token_ref, не в БД."""

    __tablename__ = "publish_accounts"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(30), unique=True)  # youtube | fake
    channel_id: Mapped[str] = mapped_column(String(100), default="")
    channel_title: Mapped[str] = mapped_column(String(200), default="")
    token_ref: Mapped[str] = mapped_column(String(500), default="")
    oauth_state: Mapped[str] = mapped_column(String(100), default="")  # захист від CSRF
    connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Publication(Base):
    """Spec 009: завантаження серії або Short. status: draft | uploading | processing |
    scheduled | published | private | failed."""

    __tablename__ = "publications"
    id: Mapped[int] = mapped_column(primary_key=True)
    episode_id: Mapped[int] = mapped_column(ForeignKey("episodes.id", ondelete="CASCADE"))
    short_id: Mapped[int | None] = mapped_column(ForeignKey("shorts.id", ondelete="CASCADE"),
                                                 nullable=True)
    provider: Mapped[str] = mapped_column(String(30), default="youtube")
    title: Mapped[str] = mapped_column(String(200), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    language: Mapped[str] = mapped_column(String(10), default="uk")
    category_id: Mapped[str] = mapped_column(String(10), default="1")  # Film & Animation
    made_for_kids: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # FR-009-02
    synthetic: Mapped[bool | None] = mapped_column(Boolean, nullable=True)  # FR-009-03
    privacy: Mapped[str] = mapped_column(String(10), default="private")
    publish_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    playlist_id: Mapped[str] = mapped_column(String(100), default="")
    thumbnail_asset_id: Mapped[int | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), nullable=True)
    thumbnail_source: Mapped[str] = mapped_column(String(20), default="")  # frame|generated|upload
    video_asset_id: Mapped[int | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    video_id: Mapped[str] = mapped_column(String(50), default="")
    upload_session: Mapped[str] = mapped_column(Text, default="")  # URI resumable-сесії
    remote: Mapped[dict] = mapped_column(JSON, default=dict)  # останній статус з YouTube
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(),
                                                 onupdate=func.now())


class ApiQuota(Base):
    """FR-009-06: витрата квоти API (день — за тихоокеанським часом, як рахує Google)."""

    __tablename__ = "api_quota"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(30), default="youtube")
    day: Mapped[str] = mapped_column(String(10))
    method: Mapped[str] = mapped_column(String(50))
    units: Mapped[int] = mapped_column(Integer, default=0)
    publication_id: Mapped[int | None] = mapped_column(
        ForeignKey("publications.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
