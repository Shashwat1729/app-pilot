"""audit chain cannot fork: unique (workspace_id, prev_hash)

Revision ID: 0003
Revises: 0002
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    dup = op.get_bind().exec_driver_sql(
        "select workspace_id, prev_hash, count(*) from audit_logs group by workspace_id, prev_hash having count(*) > 1 limit 1").first()
    if dup:
        raise RuntimeError(
            f"audit_logs already contains a forked hash chain (workspace {dup[0]}); export the table for evidence, "
            "then repair it before applying this migration. It is never rewritten automatically.")
    with op.batch_alter_table("audit_logs") as b:
        b.create_unique_constraint("uq_audit_chain", ["workspace_id", "prev_hash"])


def downgrade() -> None:
    with op.batch_alter_table("audit_logs") as b:
        b.drop_constraint("uq_audit_chain", type_="unique")
