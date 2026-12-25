import os

import pytest
from sqlalchemy import create_engine, make_url, text

from consuly.adapters.db.migrate import upgrade


@pytest.fixture(scope="session")
def database_urls() -> tuple[str, str]:
    """(owner URL, app URL) for a disposable, freshly migrated database."""
    admin_url = os.environ.get("CONSULY_TEST_DATABASE_URL")
    if not admin_url:
        if os.environ.get("CI"):
            pytest.fail("CONSULY_TEST_DATABASE_URL must be set in CI")
        pytest.skip("CONSULY_TEST_DATABASE_URL is not set; use `make test`")
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text("DROP DATABASE IF EXISTS consuly_test"))
        for role in ("consuly_owner", "consuly_app"):
            connection.execute(text(f"DROP ROLE IF EXISTS {role}"))
            connection.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD 'test'"))
        connection.execute(text("CREATE DATABASE consuly_test OWNER consuly_owner"))
    admin.dispose()

    def url(user: str) -> str:
        parts = make_url(admin_url).set(username=user, password="test", database="consuly_test")
        return parts.render_as_string(hide_password=False)

    upgrade(url("consuly_owner"))
    return url("consuly_owner"), url("consuly_app")
