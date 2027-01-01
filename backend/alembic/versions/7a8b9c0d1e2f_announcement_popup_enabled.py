"""Add popup_enabled flag to announcements without retroactively popping up historic items."""
from alembic import context, op
import sqlalchemy as sa

revision = "7a8b9c0d1e2f"
down_revision = "5fc6b7e089ab"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if context.is_offline_mode():
        cols = set()
    else:
        cols = {c["name"] for c in sa.inspect(bind).get_columns("announcements")}
    if "popup_enabled" not in cols:
        op.add_column(
            "announcements",
            sa.Column("popup_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if context.is_offline_mode():
        op.drop_column("announcements", "popup_enabled")
        return
    cols = {c["name"] for c in sa.inspect(bind).get_columns("announcements")}
    if "popup_enabled" in cols:
        op.drop_column("announcements", "popup_enabled")
