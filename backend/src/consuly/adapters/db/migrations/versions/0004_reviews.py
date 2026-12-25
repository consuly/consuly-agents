"""Store each review of an objective."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "reviews",
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("objective_id", sa.Uuid, sa.ForeignKey("consuly.objectives.id"), nullable=False),
        sa.Column("reviewer_id", sa.Uuid, sa.ForeignKey("consuly.agents.id"), nullable=False),
        sa.Column("criteria_met", sa.Boolean, nullable=False),
        sa.Column("feedback", sa.Text, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
        schema="consuly",
    )
    op.create_index("reviews_objective_id", "reviews", ["objective_id"], schema="consuly")
    op.execute("GRANT SELECT, INSERT ON consuly.reviews TO consuly_app")
