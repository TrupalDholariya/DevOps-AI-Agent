"""Exercise the local cases against the existing HTTP and Prometheus setup."""

from concurrent.futures import Future, ThreadPoolExecutor
import json
import os
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from controller import HERE, LOCK_ROUNDS, STATE, ShopKart, apply, capture, exclusive, save


API = "http://127.0.0.1:8001"
ALERTS = "http://127.0.0.1:9090/api/v1/alerts"
CASES = {
    "01": ("/reports/sales", 200, "HighLatency"),
    "02": ("/cart/items", 500, "HighErrorRate"),
    "03": ("/checkout", 500, "HighErrorRate"),
    "04": ("/checkout", 502, "HighErrorRate"),
}


def http(url: str, body: dict | None = None) -> tuple[int, bytes]:
    data = json.dumps(body).encode() if body is not None else None
    request = Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=12) as response:
            return response.status, response.read()
    except HTTPError as exc:
        with exc:
            return exc.code, exc.read()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def cli(script: str, *args: str) -> None:
    subprocess.run([sys.executable, "-B", str(HERE / script), *args],
                   check=True, timeout=90)


def fixture(shop: ShopKart, cart: str) -> None:
    shop.sql(f"INSERT INTO public.carts VALUES ('{cart}'); "
             f"INSERT INTO public.cart_items VALUES ('{cart}', 1, 1);")


def cleanup(shop: ShopKart, cart: str) -> None:
    # Match checkout's lock order if a timed-out request is still on the server.
    shop.sql(f"SELECT id FROM public.carts WHERE id = '{cart}' FOR UPDATE; "
             f"DELETE FROM public.order_items WHERE order_id IN "
             f"(SELECT id FROM public.orders WHERE cart_id = '{cart}'); "
             f"DELETE FROM public.orders WHERE cart_id = '{cart}'; "
             f"DELETE FROM public.cart_items WHERE cart_id = '{cart}'; "
             f"DELETE FROM public.carts WHERE id = '{cart}';")


def probe(case: str, cart: str) -> tuple[int, float]:
    route = CASES[case][0]
    body = {"cart_id": cart} if route == "/checkout" else None
    if route == "/cart/items":
        body = {"cart_id": cart, "product_id": 1}
    start = time.monotonic()
    try:
        status, _ = http(API + route, body)
    except OSError:
        if case != "04":
            raise
        status = 0
    return status, time.monotonic() - start


def alerts() -> list[dict]:
    status, body = http(ALERTS)
    require(status == 200, "Prometheus alerts endpoint unavailable.")
    return json.loads(body)["data"]["alerts"]


def matching(case: str, alert: dict) -> bool:
    route, _, name = CASES[case]
    labels = alert["labels"]
    return (labels.get("alertname"), labels.get("instance"), labels.get("route")) == (
        name, "api:8000", route,
    )


def wait_for_clear(case: str) -> None:
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        if not any(matching(case, alert) or payment_down(case, alert) for alert in alerts()):
            return
        time.sleep(2)
    raise RuntimeError("A matching alert from earlier traffic is still active.")


def payment_down(case: str, alert: dict) -> bool:
    labels = alert["labels"]
    return (case == "04" and labels.get("instance") == "payment:8000"
            and labels.get("alertname") == "ServiceDown")


def symptomatic(case: str, status: int, duration: float) -> bool:
    if case == "04" and status == 0:
        return True
    return status == CASES[case][1] and (case != "01" or duration > 2)


def wait_for_session_expiry() -> None:
    # The child exits before reset. The database must release the lock on its own.
    with STATE.open(encoding="utf-8") as stream:
        saved = json.load(stream)
    shop = ShopKart()
    end = time.monotonic() + LOCK_ROUNDS * 6.5 + 5
    session = saved["before"]["session"]
    while time.monotonic() < end:
        if shop.sql(f"SELECT NOT EXISTS (SELECT 1 FROM pg_stat_activity "
                    f"WHERE application_name = '{session}');") == "t":
            status, duration = probe("01", "")
            require(status == 200 and duration < 2, "Reports did not recover after expiry.")
            print("Database session expired and reports recovered before reset.", flush=True)
            return
        time.sleep(3)
    raise RuntimeError("Database session exceeded its time limit.")


def observe(case: str, cart: str, seconds: int) -> tuple[bool, list[str]]:
    deadline = time.monotonic() + seconds
    futures: list[Future[tuple[int, float]]] = []
    seen: set[str] = set()
    with ThreadPoolExecutor(max_workers=16) as pool:
        while time.monotonic() < deadline:
            futures.append(pool.submit(probe, case, cart))
            firing = [alert for alert in alerts() if alert["state"] == "firing"]
            for alert in firing:
                labels = alert["labels"]
                if matching(case, alert) or payment_down(case, alert):
                    seen.add(labels["alertname"])
            if any(matching(case, alert) for alert in firing):
                break
            # DNS lookups can outlive a client timeout. Avoid queuing enough
            # checkout requests to consume the API's full worker pool.
            time.sleep(3 if case == "04" else 0.45)
    results = [future.result() for future in futures]
    _, _, name = CASES[case]
    require(any(symptomatic(case, *result) for result in results),
            "Expected HTTP symptom was not observed.")
    return name in seen, sorted(seen)


def round_trip(shop: ShopKart, case: str, *, full: bool) -> None:
    if full:
        wait_for_clear(case)
    cart = str(uuid4())
    recovery_cart = cart
    if case != "01":
        fixture(shop, cart)
    try:
        if case == "01" and full:
            child = subprocess.run(
                [sys.executable, "-B", str(HERE / "verify.py"), "--exit-after-start"], timeout=45,
            )
            require(child.returncode == 19, "The injection child did not reach the crash simulation.")
        else:
            cli("inject.py", case)
        status, _ = http(API + "/health/ready")
        require(status == 200, "ShopKart readiness regressed unexpectedly.")
        if full:
            matched, names = observe(case, cart, 68)
            print(f"Case {case} firing result: {', '.join(names) or 'none'}"
                  f" (expected alert {'fired' if matched else 'did not fire'}).", flush=True)
        else:
            require(symptomatic(case, *probe(case, cart)), "Expected HTTP symptom did not recur.")
        if case == "01" and full:
            wait_for_session_expiry()
    finally:
        try:
            cli("reset.py")
            cli("reset.py")
            if case == "04":
                # A timed-out checkout can still complete on the server after
                # connectivity returns. Check recovery with a separate cart.
                recovery_cart = str(uuid4())
                fixture(shop, recovery_cart)
            status, duration = probe(case, recovery_cart)
            require(status == 200 and duration < 2, "Affected operation did not recover.")
        finally:
            try:
                if case != "01":
                    cleanup(shop, cart)
            finally:
                if recovery_cart != cart:
                    cleanup(shop, recovery_cart)


def run(cases: tuple[str, ...]) -> None:
    require(not STATE.exists() or not json.loads(STATE.read_text(encoding="utf-8")),
            "Reset the existing test case before verification.")
    require(http(API + "/health/ready")[0] == 200, "ShopKart is not ready.")
    shop = ShopKart()
    for case in cases:
        print(f"Verifying case {case}.", flush=True)
        with exclusive():
            before = capture(shop, case)
            save({"case": case, "before": before})
            if case == "01":
                shop.marker(before["session"])
        cli("reset.py")
        cli("reset.py")
        round_trip(shop, case, full=True)
        round_trip(shop, case, full=False)
        print(f"Case {case} recovered after both cycles.", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--exit-after-start"]:
        with exclusive():
            shop = ShopKart()
            before = capture(shop, "01")
            save({"case": "01", "before": before})
            apply(shop, "01", before)
            os._exit(19)
    if len(sys.argv) == 1:
        run(tuple(CASES))
    elif len(sys.argv) == 2 and sys.argv[1] in CASES:
        run((sys.argv[1],))
    else:
        sys.exit("Run verify.py with no arguments or a single case ID.")
