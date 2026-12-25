"""Runtime settings, read from environment variables."""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Settings:
    database_url: str = field(repr=False)
    static_dir: Path | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Settings":
        static_dir = env.get("CONSULY_STATIC_DIR")
        return cls(
            database_url=env["CONSULY_DATABASE_URL"],
            static_dir=Path(static_dir) if static_dir else None,
        )
