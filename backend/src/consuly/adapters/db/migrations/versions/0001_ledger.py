"""Create the append-only ledger.

The `consuly_app` role must exist already (deploy/postgres/init.sh). It can add
and read events but not change or delete them. There is no downgrade: dropping
the ledger would destroy the audit record.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "events",
        sa.Column("objective_id", sa.Uuid, primary_key=True),
        sa.Column("seq", sa.BigInteger, primary_key=True, autoincrement=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_kind", sa.String(16), nullable=False),
        sa.Column("actor_id", sa.Text, nullable=False),
        sa.Column("type", sa.Text, nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("usage", JSONB),
        sa.Column("prev_hash", sa.String(64), nullable=False),
        sa.Column("hash", sa.String(64), nullable=False),
        sa.CheckConstraint("seq > 0", name="events_seq_positive"),
        schema="consuly",
    )
    op.execute("GRANT USAGE ON SCHEMA consuly TO consuly_app")
    op.execute("GRANT SELECT, INSERT ON consuly.events TO consuly_app")
