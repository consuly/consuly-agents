"""Clean and fingerprint a record, so the ledger can vouch for it without copying it.

The ledger cannot forget, and records may hold personal data. Events therefore
carry a record's identifiers and its SHA-256, never its text.
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import fields, is_dataclass, replace
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING, Any
from uuid import UUID

from consuly.domain.redaction import Json, Redactor

if TYPE_CHECKING:
    from _typeshed import DataclassInstance


def redacted[T: "DataclassInstance"](record: T, redactor: Redactor) -> T:
    """The same record with secrets removed from its text."""
    changes: dict[str, Any] = {}
    for item in fields(record):
        value = getattr(record, item.name)
        if isinstance(value, str) and not isinstance(value, Enum):
            changes[item.name] = redactor.text(value)
        elif isinstance(value, tuple):
            changes[item.name] = tuple(redactor.text(text) for text in value)
    return replace(record, **changes)


def fingerprint(record: "DataclassInstance") -> str:
    body = json.dumps(
        _plain(record), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return hashlib.sha256(body.encode()).hexdigest()


def _plain(value: object) -> Json:
    match value:
        case Enum():
            return str(value.value)
        case None | bool() | int() | str():
            return value
        case UUID():
            return str(value)
        case Decimal():
            return format(value, "f")
        case tuple():
            return [_plain(item) for item in value]
        case frozenset():
            return sorted(str(item) for item in value)
        case _ if is_dataclass(value):
            plain: Mapping[str, Json] = {
                item.name: _plain(getattr(value, item.name)) for item in fields(value)
            }
            return plain
    raise TypeError(f"cannot fingerprint {type(value).__name__}")
