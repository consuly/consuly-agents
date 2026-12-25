from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest

from consuly.domain.events import (
    GENESIS_HASH,
    Actor,
    ActorKind,
    Event,
    compute_hash,
    verify_chain,
)
from consuly.domain.models import Agent, Budget, DomainError, Finding, FindingStatus, Role
from consuly.domain.redaction import REDACTED, Json, Redactor


def agent() -> Agent:
    return Agent(id=uuid4(), name="a", role=Role.REVIEWER, model="local")


def finding(author: Agent, evidence: tuple[str, ...] = ("event 3",)) -> Finding:
    return Finding(uuid4(), uuid4(), author.id, "Caching halves latency", evidence)


def test_another_agent_can_confirm_a_finding() -> None:
    reviewer = agent()
    reviewed = finding(agent()).review(reviewer, confirmed=True)
    assert reviewed.status is FindingStatus.CONFIRMED
    assert reviewed.reviewed_by == reviewer.id


def test_author_cannot_review_own_finding() -> None:
    author = agent()
    with pytest.raises(DomainError, match="own finding"):
        finding(author).review(author, confirmed=True)


def test_finding_without_evidence_can_only_be_refuted() -> None:
    unsupported = finding(agent(), evidence=())
    with pytest.raises(DomainError, match="evidence"):
        unsupported.review(agent(), confirmed=True)
    assert unsupported.review(agent(), confirmed=False).status is FindingStatus.REFUTED


def test_tools_are_denied_by_default() -> None:
    assert not agent().may_use("shell")


def test_budget_must_have_real_limits() -> None:
    with pytest.raises(DomainError):
        Budget(max_cost_usd=Decimal(1), max_tokens=0, max_seconds=60)


def chain(length: int) -> list[Event]:
    objective_id, prev, result = uuid4(), GENESIS_HASH, []
    actor = Actor(ActorKind.SYSTEM, "test")
    for seq in range(1, length + 1):
        now = datetime.now(UTC)
        payload: dict[str, Json] = {"n": seq}
        digest = compute_hash(
            objective_id=objective_id,
            seq=seq,
            occurred_at=now,
            actor=actor,
            type="test.happened",
            payload=payload,
            usage=None,
            prev_hash=prev,
        )
        result.append(
            Event(objective_id, seq, now, actor, "test.happened", payload, None, prev, digest)
        )
        prev = digest
    return result


def test_chain_detects_changes_removals_and_reordering() -> None:
    events = chain(4)
    verify_chain(events)
    for broken in (
        [events[0], replace(events[1], payload={"n": 99}), *events[2:]],
        [events[0], *events[2:]],
        [events[0], events[2], events[1], events[3]],
    ):
        with pytest.raises(DomainError, match="broken"):
            verify_chain(broken)


def test_missing_newest_events_need_an_external_head() -> None:
    events = chain(3)
    verify_chain(events[:2])  # undetectable on its own, as documented
    with pytest.raises(DomainError, match="head"):
        verify_chain(events[:2], expected_head=events[-1].hash)


def test_redactor_cleans_nested_values_and_keys() -> None:
    redactor = Redactor(["hunter2-hunter2", "short"])
    dirty: Json = {
        "a hunter2-hunter2": ["x hunter2-hunter2", {"k": "sk-ant-api03-abcdefghijklmnop"}],
        "ok": "short text \x00 \ud800",
        "n": 3,
    }
    assert redactor.json(dirty) == {
        f"a {REDACTED}": [f"x {REDACTED}", {"k": REDACTED}],
        "ok": "short text \ufffd ?",
        "n": 3,
    }
