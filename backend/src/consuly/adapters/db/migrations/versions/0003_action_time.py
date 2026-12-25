"""Reserve and count time per action, so a pause does not use up the budget."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "budget_reservations",
        sa.Column("reserved_seconds", sa.BigInteger, nullable=False, server_default="0"),
        schema="consuly",
    )
    op.alter_column(
        "budget_reservations", "reserved_seconds", server_default=None, schema="consuly"
    )
    op.add_column("budget_reservations", sa.Column("used_seconds", sa.BigInteger), schema="consuly")
    op.execute("GRANT UPDATE (used_seconds) ON consuly.budget_reservations TO consuly_app")
