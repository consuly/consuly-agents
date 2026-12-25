"""One transaction for records, controls, budget and the ledger."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncEngine

from consuly.adapters.db.control import PostgresBudget, PostgresControls
from consuly.adapters.db.ledger import PostgresLedger
from consuly.adapters.db.records import PostgresRecords
from consuly.domain.redaction import Redactor


@dataclass(frozen=True, slots=True)
class PostgresTransaction:
    records: PostgresRecords
    ledger: PostgresLedger
    controls: PostgresControls
    budget: PostgresBudget


class PostgresDatabase:
    def __init__(self, engine: AsyncEngine, redactor: Redactor) -> None:
        self._engine = engine
        self._redactor = redactor

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[PostgresTransaction]:
        async with self._engine.begin() as connection:
            yield PostgresTransaction(
                PostgresRecords(connection),
                PostgresLedger(connection, self._redactor),
                PostgresControls(connection),
                PostgresBudget(connection),
            )
