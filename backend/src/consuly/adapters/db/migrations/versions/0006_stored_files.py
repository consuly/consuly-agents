"""Store the files that a tool use leaves behind, so later uses can start from them (ADR 0012)."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    call = sa.ForeignKey("consuly.tool_calls.id")
    op.create_table(
        "stored_files",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("tool_call_id", sa.Uuid, call, nullable=False, unique=True),
        sa.Column("paths", ARRAY(sa.Text), nullable=False),
        sa.Column("files", sa.Text, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        schema="consuly",
    )
    op.execute("GRANT SELECT, INSERT ON consuly.stored_files TO consuly_app")
