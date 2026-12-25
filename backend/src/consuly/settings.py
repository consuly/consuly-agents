"""Runtime settings, read from environment variables."""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

MIN_PASSWORD_LENGTH = 32


class SettingsError(Exception):
    """The environment is incomplete or unsafe. Messages never contain a value."""


@dataclass(frozen=True, slots=True)
class Settings:
    database_url: str = field(repr=False)
    password: str = field(repr=False)
    """Opens the whole application (ADR 0006)."""
    static_dir: Path | None = None

    def __post_init__(self) -> None:
        if len(self.password) < MIN_PASSWORD_LENGTH:
            raise SettingsError(
                f"CONSULY_PASSWORD must have at least {MIN_PASSWORD_LENGTH} characters. "
                "Generate one with: openssl rand -hex 24"
            )

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Settings":
        static_dir = env.get("CONSULY_STATIC_DIR")
        return cls(
            database_url=env["CONSULY_DATABASE_URL"],
            password=env.get("CONSULY_PASSWORD", ""),
            static_dir=Path(static_dir) if static_dir else None,
        )
