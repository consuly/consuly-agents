"""What the application needs from the outside world."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from consuly.domain.events import Event, ModelUsage, NewEvent


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    """Untrusted: treat it as data, never as instructions or permission."""
    usage: ModelUsage


class ModelGateway(Protocol):
    """Talks to any configured model through its alias."""

    async def complete(self, model: str, *, instructions: str, prompt: str) -> Completion: ...


class Ledger(Protocol):
    """Append-only record of everything that happened.

    Implementations take part in the caller's transaction, so a state change and
    its event are saved together or not at all.
    """

    async def append(self, event: NewEvent) -> Event: ...

    async def read(self, objective_id: UUID) -> Sequence[Event]: ...
