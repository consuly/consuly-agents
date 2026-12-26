"""Store what agents ask of tools, who approved it and what came back (ADR 0009)."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def _table(name: str, *columns: sa.schema.SchemaItem) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.Uuid, primary_key=True),
        *columns,
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        schema="consuly",
    )


def _call() -> sa.Column[object]:
    """Unique: a call is decided once and ends once."""
    key = sa.ForeignKey("consuly.tool_calls.id")
    return sa.Column("tool_call_id", sa.Uuid, key, nullable=False, unique=True)


def upgrade() -> None:
    _table(
        "tool_calls",
        sa.Column("attempt_id", sa.Uuid, sa.ForeignKey("consuly.attempts.id"), nullable=False),
        sa.Column("tool", sa.Text, nullable=False),
        sa.Column("arguments", sa.Text, nullable=False),
    )
    _table(
        "tool_decisions",
        _call(),
        sa.Column("approved", sa.Boolean, nullable=False),
        sa.Column("decided_by", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
    )
    _table(
        "tool_results",
        _call(),
        sa.Column("outcome", sa.Text, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.CheckConstraint(
            "outcome IN ('succeeded', 'failed', 'refused', 'unknown')",
            name="tool_results_outcome",
        ),
    )
    op.create_index("tool_calls_attempt_id", "tool_calls", ["attempt_id"], schema="consuly")
    op.execute(
        "GRANT SELECT, INSERT ON consuly.tool_calls, consuly.tool_decisions, "
        "consuly.tool_results TO consuly_app"
    )
