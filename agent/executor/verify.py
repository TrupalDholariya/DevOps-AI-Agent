"""Bounded read-only probes. Alert labels never become URLs or queries."""
import math
import time

import httpx

from .state import inspect

PATHS = {"/products": "/products", "/products/{product_id}": "/products/1",
         "/search": "/search", "/health/ready": "/health/ready"}


def metric(client: httpx.Client, query: str) -> float:
    response = client.get("http://prometheus:9090/api/v1/query", params={"query": query})
    body = response.raise_for_status().json()
    rows = body["data"]["result"]
    if body["status"] != "success" or body.get("warnings") or len(rows) != 1:
        raise ValueError("Missing or ambiguous metric")
    value = float(rows[0]["value"][1])
    if not math.isfinite(value):
        raise ValueError("Invalid metric")
    return value


def sample(client: httpx.Client, service: str, routes: set[str]) -> bool:
    if service == "payment":
        # No read-only equivalent of an affected payment or checkout POST.
        if routes - {"/health/live"}:
            return False
        if client.get("http://payment:8000/health/live").raise_for_status().json() != {"status": "alive"}:
            return False
    else:
        for route in sorted(routes | {"/products", "/health/ready"}):
            if route not in PATHS:
                return False
            data = client.get("http://api:8000" + PATHS[route]).raise_for_status().json()
            if route == "/health/ready":
                if data != {"status": "ready"}:
                    return False
            elif route == "/products/{product_id}":
                if data.get("id") != 1:
                    return False
            elif not isinstance(data, list) or not data or not data[0].get("id"):
                return False
    instance = "payment" if service == "payment" else "api"
    labels = f'job="shopkart",instance="{instance}:8000"'
    up = "up{" + labels + "}"
    if metric(client, up) != 1 or not 0 <= metric(client, f"time()-timestamp({up})") <= 6:
        return False
    if service != "payment" and metric(client, 'shopkart_db_up{' + labels + '}') != 1:
        return False
    # A 5s verification probe alone cannot satisfy the 15s traffic minimum.
    for route in ({"/pay"} if service == "payment" else (routes | {"/products"}) - {"/health/ready"}):
        selector = 'shopkart_http_requests_total{' + labels + ',route="' + route + '"'
        total = metric(client, "sum(increase(" + selector + "}[15s]))")
        good = metric(client, "sum(increase(" + selector + ',status=~"2.."}[15s]))')
        if total < 6 or not math.isclose(total, good):
            return False
    return True


def verify(after: dict, routes: set[str]) -> dict:
    start = time.monotonic()
    since = None
    count = 0
    with httpx.Client(timeout=3, trust_env=False) as client:
        while time.monotonic() - start < 180:
            live = inspect(after["service"])
            if any(live[k] != after[k] for k in ("container_id", "image_id", "started_at", "restarts")):
                break
            ok = live["health"] == "healthy" and live["status"] == "running" and sample(
                client, live["service"], routes)
            now = time.monotonic()
            if not ok:
                if since is not None or now - start >= 30:
                    break
            else:
                since = now if since is None else since
                count += 1
                if now - since >= 60 and count >= 10 and now - start <= 180:
                    return {"verified": True, "samples": count, "seconds": int(now - since)}
            time.sleep(5)
    return {"verified": False, "samples": count}
