"""Apply migrations: python -m consuly.adapters.db.migrate

Uses CONSULY_OWNER_DATABASE_URL. The running app must never have this URL.
"""

import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from dbos import DBOS


def upgrade(database_url: str) -> None:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    config.attributes["database_url"] = database_url
    command.upgrade(config, "head")
    # The workflow engine keeps its progress in its own schema of the same database.
    DBOS.migrate(database_url, application_role="consuly_app")


if __name__ == "__main__":
    upgrade(os.environ["CONSULY_OWNER_DATABASE_URL"])
