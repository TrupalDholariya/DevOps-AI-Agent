import pytest

from agent.services.service_mapping import affected_service


@pytest.mark.parametrize(("instance", "route", "service"), [
    ("payment:8000", "/pay", "payment"),
    ("api:8000", "/checkout", "payment"),
    ("api:8000", "/search", "api"),
    ("api:8000", "", "api"),
    ("other:8000", "/checkout", "instance:other:8000"),
    ("", "", "unknown:abc"),
])
def test_service_mapping(instance: str, route: str, service: str) -> None:
    labels = {"alertname": "HighErrorRate", "route": route, "instance": instance}
    assert affected_service(labels, "abc") == service


def test_database_failure() -> None:
    labels = {"alertname": "DatabaseConnectionFailure", "instance": "api:8000"}
    assert affected_service(labels, "abc") == "database"
