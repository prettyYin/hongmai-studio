"""Independent framework drafts, reviews and analysis snapshots."""
from alembic import op
import sqlalchemy as sa

revision = "cdf6477cbf21"
down_revision = "2b812dc1ab95"
branch_labels = None
depends_on = None


def upgrade():
    key = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
    op.create_table("clip_framework_revisions",
        sa.Column("source_id", key, sa.ForeignKey("clip_sources.id"), primary_key=True),
        sa.Column("user_id", key, sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("revision_id", key, sa.ForeignKey("clip_revisions.id"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("analysis", sa.Integer()),
        sa.Column("restored_from", sa.Integer()),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci")


def downgrade():
    op.drop_table("clip_framework_revisions")
