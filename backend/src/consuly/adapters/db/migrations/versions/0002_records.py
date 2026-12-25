"""Store what the agents share, plus the tables for pause and budget (ADR 0007).

The app may add records but not rewrite them. It may only change a finding's
review, a control and a budget reservation.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _id() -> sa.Column[object]:
    return sa.Column("id", sa.Uuid, primary_key=True)


def _ref(name: str, table: str, *, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(name, sa.Uuid, sa.ForeignKey(f"consuly.{table}.id"), nullable=nullable)


def _text(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.Text, nullable=False)


def _texts(name: str) -> sa.Column[object]:
    return sa.Column(name, ARRAY(sa.Text), nullable=False)


def _created_at() -> sa.Column[object]:
    return sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        server_default=sa.text("clock_timestamp()"),
        nullable=False,
    )


def upgrade() -> None:
    op.create_table(
        "objectives",
        _id(),
        _text("goal"),
        _texts("success_criteria"),
        _texts("constraints"),
        sa.Column("max_cost_usd", sa.Numeric, nullable=False),
        sa.Column("max_tokens", sa.BigInteger, nullable=False),
        sa.Column("max_seconds", sa.BigInteger, nullable=False),
        _created_at(),
        schema="consuly",
    )
    op.create_table(
        "agents",
        _id(),
        _text("name"),
        sa.Column("role", sa.Text, nullable=False),
        _text("model"),
        _texts("allowed_tools"),
        _created_at(),
        sa.CheckConstraint("role IN ('planner', 'worker', 'reviewer')", name="agents_role"),
        schema="consuly",
    )
    op.create_table(
        "tasks",
        _id(),
        _ref("objective_id", "objectives"),
        _ref("created_by", "agents"),
        _text("title"),
        _text("instructions"),
        sa.Column("depends_on", ARRAY(sa.Uuid), nullable=False),
        _created_at(),
        schema="consuly",
    )
    op.create_table(
        "attempts",
        _id(),
        _ref("task_id", "tasks"),
        _ref("agent_id", "agents"),
        _text("approach"),
        _created_at(),
        schema="consuly",
    )
    op.create_table(
        "reports",
        _id(),
        _ref("attempt_id", "attempts"),
        _text("kind"),
        _text("summary"),
        _created_at(),
        sa.CheckConstraint("kind IN ('progress', 'result', 'failure')", name="reports_kind"),
        schema="consuly",
    )
    op.create_table(
        "findings",
        _id(),
        _ref("objective_id", "objectives"),
        _ref("author_id", "agents"),
        _text("statement"),
        _texts("evidence"),
        _text("status"),
        _ref("reviewed_by", "agents", nullable=True),
        _created_at(),
        sa.CheckConstraint(
            "status IN ('proposed', 'confirmed', 'refuted')", name="findings_status"
        ),
        sa.CheckConstraint(
            "(status = 'proposed') = (reviewed_by IS NULL)", name="findings_reviewed"
        ),
        sa.CheckConstraint("reviewed_by <> author_id", name="findings_other_reviewer"),
        schema="consuly",
    )
    op.create_table(
        "controls",
        sa.Column("scope", sa.Text, primary_key=True),
        sa.Column("target", sa.Text, primary_key=True),
        _text("state"),
        _text("changed_by"),
        _text("reason"),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "scope IN ('all', 'objective', 'agent', 'task', 'tool')", name="controls_scope"
        ),
        sa.CheckConstraint("state IN ('running', 'paused', 'stopped')", name="controls_state"),
        sa.CheckConstraint("(scope = 'all') = (target = '')", name="controls_target"),
        schema="consuly",
    )
    op.create_table(
        "budget_reservations",
        _id(),
        _ref("objective_id", "objectives"),
        _ref("agent_id", "agents"),
        _ref("attempt_id", "attempts", nullable=True),
        sa.Column("reserved_tokens", sa.BigInteger, nullable=False),
        sa.Column("reserved_cost_usd", sa.Numeric),
        sa.Column("used_tokens", sa.BigInteger),
        sa.Column("used_cost_usd", sa.Numeric),
        _created_at(),
        sa.Column("settled_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("reserved_tokens >= 0", name="reservations_tokens"),
        schema="consuly",
    )
    for table, column in (
        ("tasks", "objective_id"),
        ("attempts", "task_id"),
        ("reports", "attempt_id"),
        ("findings", "objective_id"),
        ("budget_reservations", "objective_id"),
    ):
        op.create_index(f"{table}_{column}", table, [column], schema="consuly")
    # Two workers of a repeated step cannot both end the same attempt.
    op.create_index(
        "reports_one_final",
        "reports",
        ["attempt_id"],
        unique=True,
        schema="consuly",
        postgresql_where=sa.text("kind <> 'progress'"),
    )
    # Always present, so a new pause and a starting action have a row to lock.
    op.execute(
        "INSERT INTO consuly.controls (scope, target, state, changed_by, reason, changed_at) "
        "VALUES ('all', '', 'running', 'migration', 'initial state', now())"
    )
    op.execute(
        "GRANT SELECT, INSERT ON consuly.objectives, consuly.agents, consuly.tasks, "
        "consuly.attempts, consuly.reports, consuly.findings, consuly.controls, "
        "consuly.budget_reservations TO consuly_app"
    )
    op.execute("GRANT UPDATE (status, reviewed_by) ON consuly.findings TO consuly_app")
    op.execute(
        "GRANT UPDATE (state, changed_by, reason, changed_at) ON consuly.controls TO consuly_app"
    )
    op.execute(
        "GRANT UPDATE (used_tokens, used_cost_usd, settled_at) "
        "ON consuly.budget_reservations TO consuly_app"
    )
