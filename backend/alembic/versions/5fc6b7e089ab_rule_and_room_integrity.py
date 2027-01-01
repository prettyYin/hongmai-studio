"""Align rule filters and optional room/rule references without discarding orphan IDs."""
from alembic import context, op
import sqlalchemy as sa

revision = "5fc6b7e089ab"
down_revision = "c2d3e4f5a6b7"
branch_labels = None
depends_on = None

_RULES = "auto_packaging_rules"
_LINKS = (
    (_RULES, "spu_id", "brand_spus"),
    ("live_rooms", "oauth_account_id", "kuaishou_oauth_accounts"),
)


def upgrade() -> None:
    bind = op.get_bind()
    offline = context.is_offline_mode()
    inspector = None if offline else sa.inspect(bind)
    missing = set()
    for table, column, parent in _LINKS:
        if inspector is None:
            # The original MySQL upgrade already created the rule FK.
            if table != _RULES:
                missing.add(table)
            continue
        if any(fk["constrained_columns"] == [column] and fk["referred_table"] == parent
               and fk["referred_columns"] == ["id"] and fk["options"].get("ondelete", "").upper() == "SET NULL"
               for fk in inspector.get_foreign_keys(table)):
            continue
        # Check both references before changing any schema. Do not silently clear existing IDs.
        if bind.execute(sa.text(
            f"SELECT 1 FROM {table} t LEFT JOIN {parent} p ON t.{column} = p.id "
            f"WHERE t.{column} IS NOT NULL AND p.id IS NULL LIMIT 1"
        )).first():
            raise RuntimeError(f"Unresolved references in {table}.{column}. Reconcile these IDs before upgrading.")
        missing.add(table)

    if bind.dialect.name == "mysql":
        permissions_nullable = inspector is None or next(
            c["nullable"] for c in inspector.get_columns("brands") if c["name"] == "allowed_permissions"
        )
        if permissions_nullable:
            op.execute("UPDATE brands SET allowed_permissions = JSON_ARRAY() WHERE allowed_permissions IS NULL")
            op.alter_column("brands", "allowed_permissions", existing_type=sa.JSON(), nullable=False)

    nullable = inspector is None or next(
        c["nullable"] for c in inspector.get_columns(_RULES) if c["name"] == "metric_filters"
    )
    if nullable:
        empty = "JSON_OBJECT()" if bind.dialect.name == "mysql" else "'{}'"
        op.execute(sa.text(f"UPDATE auto_packaging_rules SET metric_filters = {empty} WHERE metric_filters IS NULL"))
    for table, column, parent in _LINKS:
        with op.batch_alter_table(table) as batch:
            if table == _RULES and nullable:
                batch.alter_column("metric_filters", existing_type=sa.JSON(), nullable=False)
            if table in missing:
                batch.create_foreign_key(f"fk_{table}_{column}", parent, [column], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    if op.get_bind().dialect.name == "mysql":
        op.alter_column("brands", "allowed_permissions", existing_type=sa.JSON(), nullable=True)
    for table, column, _ in reversed(_LINKS):
        with op.batch_alter_table(table) as batch:
            if table != _RULES or op.get_bind().dialect.name == "sqlite":
                batch.drop_constraint(f"fk_{table}_{column}", type_="foreignkey")
            if table == _RULES:
                batch.alter_column("metric_filters", existing_type=sa.JSON(), nullable=True)
