"""indexes for the real queries

- tickets: GET /v1/tickets filters by owner (always in demo mode), status, and channel -> one composite
  (owner, status, channel); its leading column also serves owner-only lookups, so the single-column owner index goes.
- pending_actions: GET /v1/actions and the restart_service duplicate check filter by owner + status -> (owner, status).
- runbooks: pgvector HNSW index (cosine) so the `<=>` search stays fast beyond a few hundred rows. Postgres only.

Separate from 0001 so databases that already ran 0001 (or were stamped from the pre-Alembic schema) get them too.

Revision ID: 0002
Revises: 0001
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_tickets_owner_status_channel", "tickets", ["owner", "status", "channel"], if_not_exists=True)
    op.drop_index("ix_tickets_owner", "tickets", if_exists=True)  # absent on pre-Alembic databases
    op.create_index("ix_pending_actions_owner_status", "pending_actions", ["owner", "status"], if_not_exists=True)
    op.drop_index("ix_pending_actions_owner", "pending_actions", if_exists=True)
    if op.get_bind().dialect.name == "postgresql":
        op.create_index("ix_runbooks_embedding_hnsw", "runbooks", ["embedding"], postgresql_using="hnsw",
                        if_not_exists=True, postgresql_ops={"embedding": "vector_cosine_ops"})


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.drop_index("ix_runbooks_embedding_hnsw", "runbooks")
    op.create_index("ix_pending_actions_owner", "pending_actions", ["owner"], if_not_exists=True)
    op.drop_index("ix_pending_actions_owner_status", "pending_actions")
    op.create_index("ix_tickets_owner", "tickets", ["owner"], if_not_exists=True)
    op.drop_index("ix_tickets_owner_status_channel", "tickets")
