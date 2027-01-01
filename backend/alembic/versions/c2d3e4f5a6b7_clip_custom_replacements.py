"""Add clip_custom_replacements table.

Revision ID: c2d3e4f5a6b7
Revises: a9b8c7d6e5f4
Create Date: 2027-01-01 10:45:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op

revision = "c2d3e4f5a6b7"
down_revision = "a9b8c7d6e5f4"
branch_labels = None
depends_on = None


def _is_offline() -> bool:
    return context.is_offline_mode()


def _has_table(insp, name: str, *, default_if_offline: bool = False) -> bool:
    if insp is None:
        return default_if_offline
    return name in set(insp.get_table_names())


def upgrade() -> None:
    bind = op.get_bind()
    insp = None if _is_offline() else sa.inspect(bind)
    bigint = sa.BigInteger().with_variant(sa.Integer(), "sqlite")

    if not _has_table(insp, "clip_custom_replacements"):
        op.create_table(
            "clip_custom_replacements",
            sa.Column("id", bigint, primary_key=True, autoincrement=True),
            sa.Column("user_id", bigint, sa.ForeignKey("users.id"), nullable=False),
            sa.Column("source_id", bigint, sa.ForeignKey("clip_sources.id"), nullable=False),
            sa.Column("slot_key", sa.String(64), nullable=False),
            sa.Column("level", sa.String(16), nullable=False),
            sa.Column("storage_key", sa.String(240), nullable=False),
            sa.Column("cover_key", sa.String(240), nullable=True),
            sa.Column("original_name", sa.String(255), nullable=False),
            sa.Column("duration_ms", sa.Integer(), nullable=False),
            sa.Column("width", sa.Integer(), nullable=False),
            sa.Column("height", sa.Integer(), nullable=False),
            sa.Column("has_audio", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("size_bytes", bigint, nullable=False),
            sa.Column("audio_mode", sa.String(16), nullable=False, server_default="original"),
            sa.Column("has_subtitles", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("trim_start_ms", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("trim_end_ms", sa.Integer(), nullable=True),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("staged_media", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_by", bigint, nullable=True),
            sa.UniqueConstraint(
                "user_id",
                "source_id",
                "slot_key",
                name="uq_clip_custom_repl_user_source_slot",
            ),
            mysql_charset="utf8mb4",
            mysql_collate="utf8mb4_unicode_ci",
        )
        op.create_index("ix_clip_custom_replacements_source_id", "clip_custom_replacements", ["source_id"])
        op.create_index("ix_clip_custom_repl_user_source", "clip_custom_replacements", ["user_id", "source_id"])
        op.create_index("ix_clip_custom_replacements_deleted_at", "clip_custom_replacements", ["deleted_at"])
        op.create_index("ix_clip_custom_replacements_deleted_by", "clip_custom_replacements", ["deleted_by"])


def downgrade() -> None:
    bind = op.get_bind()
    insp = None if _is_offline() else sa.inspect(bind)
    if _has_table(insp, "clip_custom_replacements"):
        op.drop_table("clip_custom_replacements")
