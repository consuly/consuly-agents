from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from consuly.api.app import create_app
from consuly.settings import Settings

UNREACHABLE = "postgresql+psycopg://user:hidden-password@127.0.0.1:1/none"


def test_health_works_without_a_database_but_readiness_does_not() -> None:
    with TestClient(create_app(Settings(UNREACHABLE))) as client:
        assert client.get("/healthz").json() == {"status": "ok"}
        response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


@pytest.mark.db
def test_ready_when_migrated(database_urls: tuple[str, str]) -> None:
    with TestClient(create_app(Settings(database_urls[1]))) as client:
        assert client.get("/readyz").status_code == 200


def test_serves_the_ui_with_security_headers(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<h1>Consuly</h1>")
    with TestClient(create_app(Settings(UNREACHABLE, tmp_path))) as client:
        response = client.get("/")
        assert "Consuly" in response.text
        assert response.headers["X-Frame-Options"] == "DENY"
        assert client.get("/healthz").json() == {"status": "ok"}


def test_settings_do_not_print_the_database_password() -> None:
    assert "hidden-password" not in repr(Settings(UNREACHABLE))
