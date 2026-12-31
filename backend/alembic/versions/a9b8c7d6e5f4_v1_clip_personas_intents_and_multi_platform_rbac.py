"""Add clip_intent_terms, clip_personas, multi-platform RBAC tables & columns.

Revision ID: a9b8c7d6e5f4
Revises: cdf6477cbf21
Create Date: 2026-12-31 13:50:00
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op

revision = "a9b8c7d6e5f4"
down_revision = "cdf6477cbf21"
branch_labels = None
depends_on = None


def _is_offline() -> bool:
    return context.is_offline_mode()


def _is_sqlite(bind) -> bool:
    if _is_offline():
        return context.get_context().dialect.name == "sqlite"
    return bind.dialect.name == "sqlite"


def _has_table(insp, name: str, *, default_if_offline: bool = False) -> bool:
    if insp is None:
        return default_if_offline
    return name in set(insp.get_table_names())


def _has_column(insp, table: str, column: str, *, default_if_offline: bool = False) -> bool:
    if insp is None:
        return default_if_offline
    if not _has_table(insp, table):
        return False
    return column in {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    insp = None if _is_offline() else sa.inspect(bind)
    is_sqlite = _is_sqlite(bind)
    bigint = sa.BigInteger().with_variant(sa.Integer(), "sqlite")

    if not _has_table(insp, "clip_intent_terms"):
        op.create_table(
            "clip_intent_terms",
            sa.Column("id", bigint, primary_key=True, autoincrement=True),
            sa.Column("spu_id", bigint, sa.ForeignKey("brand_spus.id"), nullable=False),
            sa.Column("sg_function", sa.String(24), nullable=False),
            sa.Column("subject_zone", sa.String(32), nullable=False),
            sa.Column("intent_name", sa.String(64), nullable=False),
            sa.Column("aliases", sa.JSON(), nullable=False),
            sa.Column("usage_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("spu_id", "sg_function", "subject_zone", "intent_name", name="uq_clip_intent_spu_slot"),
        )
        op.create_index("ix_clip_intent_terms_spu_id", "clip_intent_terms", ["spu_id"])
        op.create_index("ix_clip_intent_spu_func", "clip_intent_terms", ["spu_id", "sg_function", "subject_zone"])

    if not _has_table(insp, "clip_personas"):
        op.create_table(
            "clip_personas",
            sa.Column("id", bigint, primary_key=True, autoincrement=True),
            sa.Column("brand_id", bigint, sa.ForeignKey("brands.id"), nullable=False),
            sa.Column("name", sa.String(64), nullable=False),
            sa.Column("persona_role", sa.String(24), nullable=False, server_default="KOC"),
            sa.Column("face_embeddings", sa.JSON(), nullable=False),
            sa.Column("voice_embeddings", sa.JSON(), nullable=False),
            sa.Column("avatar_b64", sa.Text(), nullable=True),
            sa.Column("status", sa.String(24), nullable=False, server_default="active"),
            sa.Column("usage_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("brand_id", "name", name="uq_clip_persona_brand_name"),
        )
        op.create_index("ix_clip_personas_brand_id", "clip_personas", ["brand_id"])
        op.create_index("ix_clip_persona_brand_role", "clip_personas", ["brand_id", "persona_role"])
    elif not _has_column(insp, "clip_personas", "voice_embeddings"):
        op.add_column(
            "clip_personas",
            sa.Column(
                "voice_embeddings",
                sa.JSON(),
                nullable=True if not is_sqlite else False,
                server_default="'[]'" if is_sqlite else None,
            ),
        )

    if not _has_table(insp, "platforms"):
        op.create_table(
            "platforms",
            sa.Column("id", bigint, primary_key=True, autoincrement=True),
            sa.Column("code", sa.String(64), nullable=False),
            sa.Column("name", sa.String(100), nullable=False),
            sa.Column("accent_color", sa.String(32), nullable=True),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("is_system", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("restrict_permissions", sa.Boolean(), nullable=False, server_default="0"),
            sa.Column("allowed_permissions", sa.JSON(), nullable=False),
            sa.Column("created_by", bigint, nullable=True),
            sa.Column("updated_by", bigint, nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.func.now()),
            sa.Column("deleted_at", sa.DateTime(), nullable=True),
            sa.Column("deleted_by", bigint, nullable=True),
            sa.UniqueConstraint("name", name="uq_platforms_name"),
        )
        op.create_index("ix_platforms_code", "platforms", ["code"], unique=True)
        op.create_index("ix_platforms_created_by", "platforms", ["created_by"])
        op.create_index("ix_platforms_updated_by", "platforms", ["updated_by"])
        op.create_index("ix_platforms_deleted_by", "platforms", ["deleted_by"])
        op.create_index("ix_platforms_deleted_at", "platforms", ["deleted_at"])

    if not _has_table(insp, "user_platforms"):
        op.create_table(
            "user_platforms",
            sa.Column("user_id", bigint, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("platform_id", bigint, sa.ForeignKey("platforms.id", ondelete="CASCADE"), primary_key=True),
        )

    if not _has_table(insp, "user_permission_overrides"):
        op.create_table(
            "user_permission_overrides",
            sa.Column("user_id", bigint, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("permission_code", sa.String(100), primary_key=True),
            sa.Column("effect", sa.String(16), nullable=False),
        )

    if _has_table(insp, "brands", default_if_offline=True):
        if not _has_column(insp, "brands", "restrict_permissions"):
            op.add_column(
                "brands",
                sa.Column("restrict_permissions", sa.Boolean(), nullable=False, server_default="0"),
            )
        if not _has_column(insp, "brands", "allowed_permissions"):
            op.add_column(
                "brands",
                sa.Column(
                    "allowed_permissions",
                    sa.JSON(),
                    nullable=True if not is_sqlite else False,
                    server_default="'[]'" if is_sqlite else None,
                ),
            )

    if _has_table(insp, "clip_sources", default_if_offline=True) and not _has_column(insp, "clip_sources", "platform_code"):
        op.add_column(
            "clip_sources",
            sa.Column("platform_code", sa.String(64), nullable=False, server_default="kuaishou"),
        )
        op.create_index("ix_clip_sources_platform_code", "clip_sources", ["platform_code"])

    if _has_table(insp, "clip_uploads", default_if_offline=True) and not _has_column(insp, "clip_uploads", "platform_code"):
        op.add_column(
            "clip_uploads",
            sa.Column("platform_code", sa.String(64), nullable=False, server_default="kuaishou"),
        )
        op.create_index("ix_clip_uploads_platform_code", "clip_uploads", ["platform_code"])


def downgrade() -> None:
    bind = op.get_bind()
    offline = _is_offline()
    insp = None if offline else sa.inspect(bind)
    is_sqlite = _is_sqlite(bind)

    if _has_table(insp, "clip_uploads", default_if_offline=True) and _has_column(
        insp, "clip_uploads", "platform_code", default_if_offline=True
    ):
        if is_sqlite and not offline:
            with op.batch_alter_table("clip_uploads") as batch_op:
                batch_op.drop_index("ix_clip_uploads_platform_code")
                batch_op.drop_column("platform_code")
        else:
            op.drop_index("ix_clip_uploads_platform_code", table_name="clip_uploads")
            op.drop_column("clip_uploads", "platform_code")

    if _has_table(insp, "clip_sources", default_if_offline=True) and _has_column(
        insp, "clip_sources", "platform_code", default_if_offline=True
    ):
        if is_sqlite and not offline:
            with op.batch_alter_table("clip_sources") as batch_op:
                batch_op.drop_index("ix_clip_sources_platform_code")
                batch_op.drop_column("platform_code")
        else:
            op.drop_index("ix_clip_sources_platform_code", table_name="clip_sources")
            op.drop_column("clip_sources", "platform_code")

    if _has_table(insp, "brands", default_if_offline=True):
        drop_brand_cols = [
            col
            for col in ("allowed_permissions", "restrict_permissions")
            if _has_column(insp, "brands", col, default_if_offline=True)
        ]
        if drop_brand_cols:
            if is_sqlite and not offline:
                with op.batch_alter_table("brands") as batch_op:
                    for col in drop_brand_cols:
                        batch_op.drop_column(col)
            else:
                for col in drop_brand_cols:
                    op.drop_column("brands", col)

    for table in ("user_permission_overrides", "user_platforms", "platforms", "clip_personas", "clip_intent_terms"):
        if _has_table(insp, table, default_if_offline=True):
            op.drop_table(table)
