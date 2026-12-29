from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.exc import OperationalError

from app import metrics
from app.common import application


def test_request_metrics() -> None:
    app = application("test", "v1")

    @app.get("/test/{key}")
    def error(key: str) -> None:
        raise RuntimeError("sample failure")

    client = TestClient(app)
    count = metrics.requests.labels("/test/{key}", "500")
    before = count._value.get()
    assert client.get("/test/abc").status_code == 500
    client.get("/health/live")
    data = client.get("/metrics").text
    assert count._value.get() == before + 1
    assert 'shopkart_http_request_duration_seconds_count{route="/test/{key}"}' in data
    assert "/test/abc" not in data and 'route="/health/live"' not in data
    assert "shopkart_http_requests_in_progress 0.0" in data


def test_db_readiness(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DB_PASSWORD", "")
    from app import main

    engine = MagicMock()
    monkeypatch.setattr(main, "engine", engine)
    client = TestClient(main.app)
    engine.connect.side_effect = OperationalError(None, None, Exception())
    assert client.get("/health/ready").status_code == 503
    assert "shopkart_db_up 0.0" in client.get("/metrics").text
    engine.connect.side_effect = None
    assert client.get("/health/ready").status_code == 200
    assert "shopkart_db_up 1.0" in client.get("/metrics").text
