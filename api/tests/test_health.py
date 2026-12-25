from fastapi.testclient import TestClient

from app.main import app, create_app


def test_healthz_returns_ok() -> None:
    client = TestClient(app)
    response = client.get("/api/v1/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_healthz_is_independent_of_database() -> None:
    isolated_app = create_app()
    client = TestClient(isolated_app)
    response = client.get("/api/v1/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
