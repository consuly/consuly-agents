"""Store the picture that a tool use made, so models and people can look at it (ADR 0014)."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    call = sa.ForeignKey("consuly.tool_calls.id")
    op.create_table(
        "stored_images",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("tool_call_id", sa.Uuid, call, nullable=False, unique=True),
        sa.Column("width", sa.Integer, nullable=False),
        sa.Column("height", sa.Integer, nullable=False),
        sa.Column("png", sa.Text, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        schema="consuly",
    )
    op.execute("GRANT SELECT, INSERT ON consuly.stored_images TO consuly_app")
