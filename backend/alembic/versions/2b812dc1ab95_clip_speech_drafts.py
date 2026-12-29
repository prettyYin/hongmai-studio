"""Personal script changes are separate from the shared transcription."""
from alembic import op
import sqlalchemy as sa

revision = "2b812dc1ab95"
down_revision = "e073bb971c48"
branch_labels = None
depends_on = None


def upgrade():
    key = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
    op.create_table("clip_speech_drafts",
        sa.Column("user_id", key, sa.ForeignKey("users.id"), primary_key=True),
        sa.Column("source_id", key, sa.ForeignKey("clip_sources.id"), primary_key=True),
        sa.Column("parent", key, primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("edits", sa.JSON(), nullable=False),
        mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci")


def downgrade():
    op.drop_table("clip_speech_drafts")
