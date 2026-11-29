"""unique task idempotency key per workspace and unique event sequence per task

Revision ID: 0002
Revises: 0001
"""
from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("execution_events") as b:
        b.drop_index("ix_events_task_seq")
        b.create_index("ix_events_task_seq", ["task_id", "seq"], unique=True)
    with op.batch_alter_table("tasks") as b:
        b.create_index("uq_tasks_ws_idem", ["workspace_id", "idempotency_key"], unique=True)


def downgrade() -> None:
    with op.batch_alter_table("tasks") as b:
        b.drop_index("uq_tasks_ws_idem")
    with op.batch_alter_table("execution_events") as b:
        b.drop_index("ix_events_task_seq")
        b.create_index("ix_events_task_seq", ["task_id", "seq"], unique=False)
