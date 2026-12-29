import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from secrets import token_hex
from threading import Barrier
from typing import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from agent.core.config import Settings
from agent.db.models import Alert, AuditEvent, Incident, Job
from agent.main import app
from agent.schemas.alertmanager import Notification

URL = "/webhooks/alertmanager"
FIXTURES = Path("monitoring/tests/fixtures/alertmanager")


@pytest.fixture
def client() -> Iterator[TestClient]:
    settings = Settings()
    assert settings.db_user == "intake", "Run with docker compose run --rm tests"
    assert (settings.db_host, settings.db_name) == ("test-db", "agent_test"), (
        "Run the agent suite with docker compose run --rm tests"
    )
    with TestClient(app) as test:
        test.headers["Authorization"] = "Bearer " + app.state.token.decode()
        yield test
        # Close remaining occurrences through intake so the next test starts idle.
        with Session(app.state.engine) as session:
            for alert in session.scalars(select(Alert).filter_by(status="firing")):
                body = dict(alert.raw_payload, status="resolved",
                            endsAt=alert.starts_at.isoformat())
                assert test.post(URL, json={"version": "4", "status": "resolved",
                                            "alerts": [body]}).status_code == 200


@pytest.fixture
def pair() -> tuple[dict, dict]:
    fingerprint = token_hex(8)

    def load(status: str) -> dict:
        body = json.loads((FIXTURES / f"payment_HighErrorRate_{status}.json").read_text())
        body["alerts"][0]["fingerprint"] = fingerprint
        return body

    return load("firing"), load("resolved")


def counts() -> tuple[int, ...]:
    with Session(app.state.engine) as session:
        return tuple(session.scalar(select(func.count(model.id)))
                     for model in (Incident, Alert, Job, AuditEvent))


def test_captured_notifications() -> None:
    paths = list(FIXTURES.glob("*.json"))
    assert len(paths) >= 18
    for path in paths:
        Notification.model_validate_json(path.read_bytes())


def test_rejections(client: TestClient, pair: tuple) -> None:
    before = counts()
    firing, _ = pair
    assert client.post(URL, content=b"{").status_code == 422
    assert client.post(URL, content=b"x" * 1048577).status_code == 413
    assert client.post(URL, json=firing, headers={"Authorization": "Bearer invalid"}).status_code == 401
    del firing["alerts"][0]["startsAt"]
    assert client.post(URL, json=firing).status_code == 422
    del client.headers["Authorization"]
    assert client.post(URL, json=firing).status_code == 401
    assert counts() == before


@pytest.mark.parametrize("number", [3, 20])
def test_duplicates(client: TestClient, pair: tuple, number: int) -> None:
    before = counts()
    firing, _ = pair
    barrier = Barrier(number, timeout=10)

    def send(_: int) -> int:
        barrier.wait()
        return client.post(URL, json=firing).status_code

    if number == 3:
        for _ in range(number):
            assert client.post(URL, json=firing).status_code == 200
    else:
        with ThreadPoolExecutor(number) as pool:
            assert list(pool.map(send, range(number))) == [200] * number
    assert tuple(a - b for a, b in zip(counts(), before)) == (1, 1, 1, number)
    with Session(app.state.engine) as session:
        alert = session.scalar(select(Alert).filter_by(fingerprint=firing["alerts"][0]["fingerprint"]))
        assert alert.delivery_count == number
        assert session.get(Incident, alert.incident_id).status == "open"
        assert session.scalar(select(Job).filter_by(incident_id=alert.incident_id)).status == "pending"


def test_resolution_and_recurrence(client: TestClient, pair: tuple) -> None:
    firing, resolved = pair
    before = counts()
    for body in (firing, resolved, resolved, firing):
        assert client.post(URL, json=body).status_code == 200
    with Session(app.state.engine) as session:
        alert = session.scalar(select(Alert).filter_by(fingerprint=firing["alerts"][0]["fingerprint"]))
        assert alert.status == "resolved" and alert.delivery_count == 4
        assert session.get(Incident, alert.incident_id).status == "resolved"
        job = session.scalar(select(Job).filter_by(incident_id=alert.incident_id))
        assert (job.status, job.revision) == ("pending", 2)
    firing["alerts"][0]["startsAt"] = resolved["alerts"][0]["endsAt"]
    assert client.post(URL, json=firing).status_code == 200
    assert tuple(a - b for a, b in zip(counts(), before)) == (2, 2, 2, 5)


def test_resolution_first(client: TestClient, pair: tuple) -> None:
    before = counts()
    for body in reversed(pair):
        assert client.post(URL, json=body).status_code == 200
    assert tuple(a - b for a, b in zip(counts(), before)) == (0, 1, 0, 2)


def test_group_and_rollback(client: TestClient, pair: tuple) -> None:
    firing, resolved = pair
    firing["alerts"].append(dict(resolved["alerts"][0], fingerprint=token_hex(8)))
    before = counts()

    def fail_job(*args: object) -> None:
        raise OperationalError("job insert", {}, Exception())

    event.listen(Job, "before_insert", fail_job)
    try:
        assert client.post(URL, json=firing).status_code == 503
    finally:
        event.remove(Job, "before_insert", fail_job)
    assert counts() == before
    assert client.post(URL, json=firing).status_code == 200
    assert tuple(a - b for a, b in zip(counts(), before)) == (1, 2, 1, 2)


@pytest.fixture
def payment(pair: tuple) -> tuple:
    bodies = deepcopy(pair)
    fingerprint = token_hex(8)
    for body in bodies:
        item = body["alerts"][0]
        item["fingerprint"] = fingerprint
        item["labels"].update(instance="payment:8000", route="/pay")
    return bodies


def send_parallel(client: TestClient, bodies: list[dict]) -> None:
    barrier = Barrier(len(bodies), timeout=15)

    def send(body: dict) -> int:
        barrier.wait()
        return client.post(URL, json=body).status_code

    with ThreadPoolExecutor(len(bodies)) as pool:
        assert list(pool.map(send, bodies)) == [200] * len(bodies)


def check_payment(bodies: list[dict], firing: int) -> int:
    keys = [body["alerts"][0]["fingerprint"] for body in bodies]
    with Session(app.state.engine) as session:
        alerts = session.scalars(select(Alert).where(Alert.fingerprint.in_(keys))).all()
        assert len(alerts) == len(keys)
        assert sum(a.status == "firing" for a in alerts) == firing
        assert len({a.incident_id for a in alerts}) == 1
        incident = session.get(Incident, alerts[0].incident_id)
        assert incident.service == "payment"
        assert incident.status == ("open" if firing else "resolved")
        assert (incident.resolved_at is None) == bool(firing)
        job = session.scalars(select(Job).filter_by(incident_id=incident.id)).one()
        assert job.status == "pending"
        return incident.id


def test_pay_alone(client: TestClient, payment: tuple) -> None:
    before = counts()
    assert client.post(URL, json=payment[0]).status_code == 200
    check_payment([payment[0]], 1)
    assert tuple(a - b for a, b in zip(counts(), before)) == (1, 1, 1, 1)


@pytest.mark.parametrize("pay_first", [True, False])
def test_both_orders(client: TestClient, pair: tuple, payment: tuple, pay_first: bool) -> None:
    first, second = (payment, pair) if pay_first else (pair, payment)
    before = counts()
    bodies = [first[0], second[0]]
    for body in bodies:
        assert client.post(URL, json=body).status_code == 200
    original = check_payment(bodies, 2)
    for body in (first[1], first[1], first[0]):
        assert client.post(URL, json=body).status_code == 200
        assert check_payment(bodies, 1) == original
    assert client.post(URL, json=second[1]).status_code == 200
    assert check_payment(bodies, 0) == original
    assert tuple(a - b for a, b in zip(counts(), before)) == (1, 2, 1, 6)


def test_parallel_services(client: TestClient, pair: tuple, payment: tuple) -> None:
    before = counts()
    bodies = [pair[0], payment[0]]
    send_parallel(client, bodies * 10)
    original = check_payment(bodies, 2)
    send_parallel(client, [pair[1], payment[1]])
    assert check_payment(bodies, 0) == original
    assert tuple(a - b for a, b in zip(counts(), before)) == (1, 2, 1, 22)


def test_distinct_services(client: TestClient, pair: tuple, payment: tuple) -> None:
    pair[0]["alerts"][0]["labels"]["route"] = "/products"
    before = counts()
    send_parallel(client, [pair[0], payment[0]])
    assert tuple(a - b for a, b in zip(counts(), before)) == (2, 2, 2, 2)
    with Session(app.state.engine) as session:
        assert set(session.scalars(select(Incident.service).filter_by(status="open"))) == {"api", "payment"}


def test_mixed_notification(client: TestClient, pair: tuple, payment: tuple) -> None:
    assert client.post(URL, json=pair[0]).status_code == 200
    original = check_payment([pair[0]], 1)
    mixed = deepcopy(payment[0])
    mixed["alerts"].insert(0, pair[1]["alerts"][0])
    assert client.post(URL, json=mixed).status_code == 200
    assert check_payment([pair[0], payment[0]], 1) == original
