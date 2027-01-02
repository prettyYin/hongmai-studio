"""Replace global clip_sources unique index with per-user unique index.

Revision ID: 8b9c0d1e2f3a
Revises: 7a8b9c0d1e2f
Create Date: 2027-01-02 14:55:00.000000
"""

from __future__ import annotations

from alembic import context, op
from sqlalchemy import inspect

revision = "8b9c0d1e2f3a"
down_revision = "7a8b9c0d1e2f"
branch_labels = None
depends_on = None


def _constraint_names(bind, *, offline_default: set[str]) -> set[str]:
    if context.is_offline_mode():
        return set(offline_default)
    insp = inspect(bind)
    names = {idx["name"] for idx in insp.get_indexes("clip_sources") if idx.get("name")}
    names.update(uc["name"] for uc in insp.get_unique_constraints("clip_sources") if uc.get("name"))
    return names


def upgrade() -> None:
    bind = op.get_bind()
    names = _constraint_names(bind, offline_default={"uq_clip_sources_destination"})
    has_new = "uq_clip_sources_dest_user" in names
    has_old = "uq_clip_sources_destination" in names
    if has_new and not has_old:
        return

    if bind.dialect.name == "mysql":
        # MySQL FK on spu_id requires an index covering spu_id at all times: ADD first, then DROP.
        if not has_new:
            op.create_unique_constraint(
                "uq_clip_sources_dest_user",
                "clip_sources",
                ["spu_id", "destination", "content_sha256", "created_by"],
            )
        if has_old:
            op.drop_constraint("uq_clip_sources_destination", "clip_sources", type_="unique")
    else:
        with op.batch_alter_table("clip_sources") as batch_op:
            if not has_new:
                batch_op.create_unique_constraint(
                    "uq_clip_sources_dest_user",
                    ["spu_id", "destination", "content_sha256", "created_by"],
                )
            if has_old:
                batch_op.drop_constraint("uq_clip_sources_destination", type_="unique")


def downgrade() -> None:
    bind = op.get_bind()
    names = _constraint_names(bind, offline_default={"uq_clip_sources_dest_user"})
    has_new = "uq_clip_sources_dest_user" in names
    has_old = "uq_clip_sources_destination" in names
    if has_old and not has_new:
        return

    if bind.dialect.name == "mysql":
        if not has_old:
            op.create_unique_constraint(
                "uq_clip_sources_destination",
                "clip_sources",
                ["spu_id", "destination", "content_sha256"],
            )
        if has_new:
            op.drop_constraint("uq_clip_sources_dest_user", "clip_sources", type_="unique")
    else:
        with op.batch_alter_table("clip_sources") as batch_op:
            if not has_old:
                batch_op.create_unique_constraint(
                    "uq_clip_sources_destination",
                    ["spu_id", "destination", "content_sha256"],
                )
            if has_new:
                batch_op.drop_constraint("uq_clip_sources_dest_user", type_="unique")
