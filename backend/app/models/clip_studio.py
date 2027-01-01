"""User locks, render reservations and independent attribution for generated movies."""
from datetime import datetime

from sqlalchemy import JSON, Boolean, ForeignKey, Index, Integer, String, UniqueConstraint, false
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BigIntPK, BigIntType, MYSQL_TABLE_ARGS, SoftDeleteMixin, TimestampMixin


class ClipLocks(Base):
    __tablename__ = "clip_locks"
    __table_args__ = MYSQL_TABLE_ARGS
    user_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("users.id"), primary_key=True)
    source_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_sources.id"), primary_key=True)
    version: Mapped[int]
    items: Mapped[list] = mapped_column(JSON)
    opening_unlocked: Mapped[bool] = mapped_column(default=False, server_default=false())


class ClipSpeechDraft(Base):
    __tablename__ = "clip_speech_drafts"
    __table_args__ = MYSQL_TABLE_ARGS
    user_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("users.id"), primary_key=True)
    source_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_sources.id"), primary_key=True)
    # Zero is the original workspace. Removing a parent never cascades to another draft.
    parent: Mapped[int] = mapped_column(BigIntType, primary_key=True)
    version: Mapped[int]
    edits: Mapped[dict] = mapped_column(JSON)


class ClipOutput(Base):
    __tablename__ = "clip_outputs"
    __table_args__ = (Index("ix_output_history", "user_id", "source_id"), MYSQL_TABLE_ARGS)
    job_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_jobs.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("users.id"))
    source_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_sources.id"))
    parent_id: Mapped[int | None] = mapped_column(BigIntType, ForeignKey("clip_jobs.id"))
    batch: Mapped[str] = mapped_column(String(32), index=True)
    reservation: Mapped[str | None] = mapped_column(String(64), unique=True)
    trial: Mapped[bool]
    submitted: Mapped[datetime]
    deleted_at: Mapped[datetime | None]
    filename: Mapped[str | None] = mapped_column(String(250), unique=True)
    estimate: Mapped[int] = mapped_column(BigIntType)
    details: Mapped[dict] = mapped_column(JSON)


class ClipOutputSerial(Base):
    __tablename__ = "clip_output_serials"
    __table_args__ = MYSQL_TABLE_ARGS
    prefix: Mapped[str] = mapped_column(String(240), primary_key=True)
    serial: Mapped[int]


class ClipPlacement(Base):
    __tablename__ = "clip_placements"
    __table_args__ = MYSQL_TABLE_ARGS
    output_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_outputs.job_id"), primary_key=True)
    start_frame: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_assets.id"), primary_key=True, index=True)
    details: Mapped[dict] = mapped_column(JSON)


class ClipCustomReplacement(Base, TimestampMixin, SoftDeleteMixin):
    __tablename__ = "clip_custom_replacements"
    __table_args__ = (
        UniqueConstraint("user_id", "source_id", "slot_key", name="uq_clip_custom_repl_user_source_slot"),
        Index("ix_clip_custom_repl_user_source", "user_id", "source_id"),
        MYSQL_TABLE_ARGS,
    )

    id: Mapped[BigIntPK]
    user_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("users.id"), nullable=False)
    source_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_sources.id"), nullable=False, index=True)
    slot_key: Mapped[str] = mapped_column(String(64), nullable=False)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(240), nullable=False)
    cover_key: Mapped[str | None] = mapped_column(String(240), nullable=True)
    original_name: Mapped[str] = mapped_column(String(255), nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    has_audio: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    size_bytes: Mapped[int] = mapped_column(BigIntType, nullable=False)
    audio_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="original")
    has_subtitles: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    trim_start_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    trim_end_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    staged_media: Mapped[dict | None] = mapped_column(JSON, nullable=True)
