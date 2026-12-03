"""guards and observability columns

- tickets.session: the conversation (demo visitor or phone call) that opened a ticket, for one ticket per
  category across the turns of a call.
- runbooks.content_hash, runbooks.embedder: re-embed a runbook only when its text or the embedder changed.
- pending_actions.session / decided_by: who asked and who decided; pending_key + a unique index: one waiting
  restart per service and owner, enforced by the database.
- agent_runs.channel / model.

Idempotent: create_schema() may already have added these columns to an older database.

Revision ID: 0003
Revises: 0002
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS = [("tickets", "session", sa.String(80)), ("runbooks", "content_hash", sa.String(64)),
           ("runbooks", "embedder", sa.String(64)), ("pending_actions", "session", sa.String(80)),
           ("pending_actions", "decided_by", sa.String(80)), ("pending_actions", "pending_key", sa.String(200)),
           ("agent_runs", "channel", sa.String(8)), ("agent_runs", "model", sa.String(120))]


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    for table, column, type_ in COLUMNS:
        if column not in {c["name"] for c in insp.get_columns(table)}:
            op.add_column(table, sa.Column(column, type_, nullable=True))
    op.create_index("ix_tickets_session", "tickets", ["session"], if_not_exists=True)
    op.create_index("uq_pending_actions_pending_key", "pending_actions", ["pending_key"], unique=True,
                    if_not_exists=True)


def downgrade() -> None:
    op.drop_index("uq_pending_actions_pending_key", "pending_actions")
    op.drop_index("ix_tickets_session", "tickets")
    for table in ("tickets", "runbooks", "pending_actions", "agent_runs"):
        with op.batch_alter_table(table) as batch:
            for t, column, _ in COLUMNS:
                if t == table:
                    batch.drop_column(column)
