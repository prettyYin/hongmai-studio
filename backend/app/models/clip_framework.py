"""Append-only, private annotations. Never used to compute physical cuts."""
from datetime import datetime

from sqlalchemy import JSON, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, BigIntType, MYSQL_TABLE_ARGS, utcnow_naive


class ClipFrameworkRevision(Base):
    __tablename__ = "clip_framework_revisions"
    __table_args__ = MYSQL_TABLE_ARGS

    source_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_sources.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("users.id"), primary_key=True)
    version: Mapped[int] = mapped_column(primary_key=True)
    revision_id: Mapped[int] = mapped_column(BigIntType, ForeignKey("clip_revisions.id"))
    kind: Mapped[str] = mapped_column(String(16))
    analysis: Mapped[int | None]
    restored_from: Mapped[int | None]
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow_naive)
