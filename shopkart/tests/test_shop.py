"""Integration tests against the local healthy Compose stack."""
import json
import subprocess
from uuid import UUID, uuid4

import httpx
import pytest


@pytest.fixture
def api():
    with httpx.Client(base_url="http://127.0.0.1:8001", trust_env=False) as client:
        yield client


def test_release_and_catalog(api: httpx.Client) -> None:
    assert api.get("/version").json()["version"] == "v1"
    for path in ["/health/live", "/health/ready", "/shipping/estimate", "/reports/sales"]:
        assert api.get(path).status_code == 200
    first = api.get("/products").json()[0]
    assert first == api.get(f"/products/{first['id']}").json()
    assert first in api.get("/search", params={"q": first["name"]}).json()
    assert api.get("/products/99999").status_code == 404


def test_validation(api: httpx.Client) -> None:
    assert api.post("/cart/items", json={"product_id": 1, "quantity": -1}).status_code == 422
    assert api.post("/cart/items", json={"product_id": 99999}).status_code == 404
    assert api.post("/checkout", json={"cart_id": str(uuid4())}).status_code == 404
    response = api.get("/products", headers={"X-Request-ID": "invalid"})
    UUID(response.headers["X-Request-ID"])


def test_cart(api: httpx.Client) -> None:
    item = {"product_id": 1}
    cart = api.post("/cart/items", json=item).json()
    key = cart["cart_id"]
    updated = api.post("/cart/items", json={**item, "cart_id": key}).json()
    assert updated["total"] == 2 * cart["total"] > 0
    assert api.delete(f"/cart/{key}/items/1").json()["items"] == []
    assert api.post("/checkout", json={"cart_id": key}).status_code == 409


def test_checkout_and_logs(api: httpx.Client) -> None:
    cart = api.post("/cart/items", json={"product_id": 2, "quantity": 3}).json()
    key = cart["cart_id"]
    rid = str(uuid4())
    result = api.post("/checkout", json={"cart_id": key}, headers={"X-Request-ID": rid})
    assert result.status_code == 200
    assert result.headers["X-Request-ID"] == rid
    order = api.get(f"/orders/{result.json()['order_id']}").json()
    assert order["total"] == cart["total"]
    assert order["items"][0]["quantity"] == 3
    assert api.get(f"/cart/{key}").json()["items"] == []
    logs = subprocess.check_output(["docker", "compose", "logs", "--no-log-prefix",
                                    "--tail", "100", "api", "payment"], text=True)
    events = [json.loads(line) for line in logs.splitlines() if rid in line]
    assert {e["service"] for e in events} == {"shopkart", "payment"}
    assert all(e["status_code"] == 200 and e["duration_ms"] >= 0 for e in events)
