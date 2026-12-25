from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import Engine

from app.main import create_app


def test_readyz_returns_200_when_db_ready() -> None:
    fake_engine = MagicMock(spec=Engine)
    app = create_app(engine=fake_engine, startup_check=lambda _eng: None)
    with patch("app.main.check_db_ready", return_value=True), TestClient(app) as client:
        response = client.get("/api/v1/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_readyz_returns_503_when_db_unavailable() -> None:
    fake_engine = MagicMock(spec=Engine)
    app = create_app(engine=fake_engine, startup_check=lambda _eng: None)
    with patch("app.main.check_db_ready", return_value=False), TestClient(app) as client:
        response = client.get("/api/v1/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


def test_readyz_returns_503_without_lifespan_engine() -> None:
    app = create_app()
    client = TestClient(app)
    response = client.get("/api/v1/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
