"""ORM-моделі MVP-0/MVP-1 (specs 001, 002, 010). Решта сутностей додається за специфікаціями."""

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, func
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

    series: Mapped[Series] = relationship(back_populates="characters")


class Location(Base):
    """FR-001-01: локація серіалу (ліс, нора Їжачка...)."""

    __tablename__ = "locations"
    id: Mapped[int] = mapped_column(primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("series.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100))
    description_md: Mapped[str] = mapped_column(Text, default="")  # фіксовані деталі, світло

    series: Mapped[Series] = relationship(back_populates="locations")


class Shot(Base):
    __tablename__ = "shots"
    id: Mapped[int] = mapped_column(primary_key=True)
    episode_id: Mapped[int] = mapped_column(ForeignKey("episodes.id", ondelete="CASCADE"))
    code: Mapped[str] = mapped_column(String(20))  # S01_SH01, незмінний (FR-002-04)
    order: Mapped[int] = mapped_column(Integer)
    duration_s: Mapped[float] = mapped_column(Float, default=5.0)
    framing: Mapped[str] = mapped_column(String(30), default="medium")
    action: Mapped[str] = mapped_column(Text, default="")
    camera: Mapped[str] = mapped_column(String(50), default="locked-off")
    fixed_details: Mapped[str] = mapped_column(Text, default="")
    flex_details: Mapped[str] = mapped_column(Text, default="")
    branch: Mapped[str] = mapped_column(String(1), default="C")  # A | B | C
    provider_hint: Mapped[str] = mapped_column(String(50), default="")
    status: Mapped[str] = mapped_column(String(20), default="draft")

    episode: Mapped[Episode] = relationship(back_populates="shots")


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
    shot_id: Mapped[int | None] = mapped_column(ForeignKey("shots.id"), nullable=True)


class CostEntry(Base):
    __tablename__ = "cost_entries"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(50))
    amount_usd: Mapped[float] = mapped_column(Float)
    episode_id: Mapped[int | None] = mapped_column(ForeignKey("episodes.id"), nullable=True)
    job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(50))
    status: Mapped[str] = mapped_column(String(20), default="queued")
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[str] = mapped_column(Text, default="")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
