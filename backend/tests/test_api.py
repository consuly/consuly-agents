import time
from base64 import b64encode
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from consuly.api.access import OPEN_PATHS
from consuly.api.app import create_app
from consuly.settings import Settings, SettingsError

UNREACHABLE = "postgresql+psycopg://user:hidden-password@127.0.0.1:1/none"
PASSWORD = "correct-horse-battery-staple-éà-0123"


def basic(name: str, password: str) -> dict[str, str]:
    return {"Authorization": "Basic " + b64encode(f"{name}:{password}".encode()).decode()}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """The app with a UI, but without a database or a password in its requests."""
    (tmp_path / "index.html").write_text("<h1>Consuly</h1>")
    with TestClient(create_app(Settings(UNREACHABLE, PASSWORD, tmp_path))) as test_client:
        yield test_client


def test_health_works_without_a_database_but_readiness_does_not(client: TestClient) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


@pytest.mark.db
def test_ready_when_migrated(database_urls: tuple[str, str]) -> None:
    with TestClient(create_app(Settings(database_urls[1], PASSWORD))) as client:
        deadline = time.monotonic() + 10
        while client.get("/readyz").status_code != 200:
            assert time.monotonic() < deadline
            time.sleep(0.05)


def test_serves_the_ui_with_the_password(client: TestClient) -> None:
    response = client.get("/", headers=basic("ana", PASSWORD))
    assert "Consuly" in response.text
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Cache-Control"] == "no-store"


def test_every_path_except_health_needs_the_password(client: TestClient) -> None:
    routes = set(create_app(Settings(UNREACHABLE, PASSWORD)).openapi()["paths"])
    assert routes >= OPEN_PATHS | {"/api/objectives", "/api/controls", "/api/system/events"}
    others = (routes - OPEN_PATHS) | {
        "/",
        "/index.html",
        "/openapi.json",
        "/missing",
        "/healthz/",
        "//healthz",
        "/healthz/../index.html",
        "/healthz%2f..%2findex.html",
    }
    for path in others:
        for method in ("GET", "HEAD", "POST", "DELETE", "OPTIONS"):
            response = client.request(method, path, follow_redirects=False)
            assert response.status_code == 401, (method, path)
            assert response.headers["WWW-Authenticate"].startswith("Basic ")
            assert response.headers["X-Frame-Options"] == "DENY"
            assert "<h1>" not in response.text


@pytest.mark.parametrize(
    "headers",
    [
        basic("ana", "wrong"),
        basic("ana", ""),
        basic("ana", PASSWORD + "x"),
        basic("", PASSWORD),
        basic("a\nb", PASSWORD),
        basic("a" * 65, PASSWORD),
        {"Authorization": "Basic not-base64"},
        {"Authorization": "Basic /w=="},
        {"Authorization": f"Bearer {PASSWORD.encode().hex()}"},
    ],
)
def test_refuses_wrong_or_malformed_credentials(
    client: TestClient, headers: dict[str, str]
) -> None:
    assert client.get("/", headers=headers).status_code == 401


@pytest.mark.parametrize(
    ("origin", "refused"),
    [
        (None, False),
        ("http://testserver", False),
        ("https://evil.example", True),
        ("http://testserver.evil.example", True),
        ("http://testserver:81", True),
        ("null", True),
    ],
)
def test_another_site_cannot_use_a_saved_password(
    client: TestClient, origin: str | None, refused: bool
) -> None:
    headers = basic("ana", PASSWORD) | ({"Origin": origin} if origin else {})
    status = client.post("/healthz/x", headers=headers).status_code
    assert (status == 403) is refused


@pytest.mark.parametrize("password", ["", "x" * 31])
def test_does_not_start_with_a_missing_or_short_password(password: str) -> None:
    env = {"CONSULY_DATABASE_URL": UNREACHABLE, "CONSULY_PASSWORD": password}
    with pytest.raises(SettingsError, match="at least 32") as error:
        Settings.from_env(env)
    assert not password or password not in str(error.value)
    with pytest.raises(SettingsError):
        Settings.from_env({"CONSULY_DATABASE_URL": UNREACHABLE})


def test_settings_do_not_print_passwords() -> None:
    shown = repr(Settings(UNREACHABLE, PASSWORD))
    assert "hidden-password" not in shown
    assert PASSWORD not in shown
