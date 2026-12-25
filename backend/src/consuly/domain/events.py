"""Ledger events and the hash chain that makes tampering detectable."""

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

from consuly.domain.models import DomainError
from consuly.domain.redaction import Json

GENESIS_HASH = "0" * 64

SYSTEM_CHAIN = UUID(int=0)
"""Chain for events that belong to no objective, such as registering an agent."""


class ActorKind(StrEnum):
    HUMAN = "human"
    AGENT = "agent"
    SYSTEM = "system"


@dataclass(frozen=True, slots=True)
class Actor:
    kind: ActorKind
    id: str


@dataclass(frozen=True, slots=True)
class ModelUsage:
    """What a model call used. None means unknown, which is not the same as zero."""

    provider: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: Decimal | None

    def as_json(self) -> dict[str, Json]:
        return {
            "provider": self.provider,
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": None if self.cost_usd is None else format(self.cost_usd, "f"),
        }


@dataclass(frozen=True, slots=True)
class NewEvent:
    objective_id: UUID
    actor: Actor
    type: str
    """Past-tense name such as "task.created"."""
    payload: Mapping[str, Json]
    usage: ModelUsage | None = None


@dataclass(frozen=True, slots=True)
class Event:
    objective_id: UUID
    seq: int
    occurred_at: datetime
    actor: Actor
    type: str
    payload: Mapping[str, Json]
    usage: Mapping[str, Json] | None
    prev_hash: str
    hash: str


def _reject_floats(value: object) -> None:
    """Floats do not survive storage unchanged, so they would break the hash."""
    if isinstance(value, float):
        raise DomainError("floats are not allowed in events; use a string or an integer")
    if isinstance(value, Mapping):
        for item in value.values():
            _reject_floats(item)
    elif isinstance(value, list | tuple):
        for item in value:
            _reject_floats(item)


def compute_hash(
    *,
    objective_id: UUID,
    seq: int,
    occurred_at: datetime,
    actor: Actor,
    type: str,
    payload: Mapping[str, Json],
    usage: Mapping[str, Json] | None,
    prev_hash: str,
) -> str:
    _reject_floats(payload)
    _reject_floats(usage)
    body = json.dumps(
        {
            "version": 1,
            "objective_id": str(objective_id),
            "seq": seq,
            "occurred_at": occurred_at.astimezone(UTC).isoformat(timespec="microseconds"),
            "actor": {"kind": actor.kind.value, "id": actor.id},
            "type": type,
            "payload": payload,
            "usage": usage,
            "prev_hash": prev_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def verify_chain(events: Iterable[Event], *, expected_head: str | None = None) -> None:
    """Raise DomainError if events were altered, removed or reordered.

    Removing the newest events leaves a valid shorter chain. Pass `expected_head`,
    a hash kept outside this database, to detect that too.
    """
    prev_hash = GENESIS_HASH
    seq = 0
    for seq, event in enumerate(events, start=1):
        computed = compute_hash(
            objective_id=event.objective_id,
            seq=event.seq,
            occurred_at=event.occurred_at,
            actor=event.actor,
            type=event.type,
            payload=event.payload,
            usage=event.usage,
            prev_hash=event.prev_hash,
        )
        if event.seq != seq or event.prev_hash != prev_hash or event.hash != computed:
            raise DomainError(f"ledger chain is broken at event {seq}")
        prev_hash = event.hash
    if expected_head is not None and prev_hash != expected_head:
        raise DomainError(f"ledger head does not match after {seq} events")
