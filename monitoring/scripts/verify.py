import json
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "shopkart"))
from scripts import controller as shop

FIXTURES = ROOT / "monitoring/tests/fixtures/alertmanager"
CASES = {
    "bad-release": ("HighErrorRate", "/products/{product_id}"),
    "configuration": ("HighErrorRate", "/shipping/estimate"),
    "payment": ("HighErrorRate", "/checkout"),
    "latency": ("HighLatency", "/search"),
    "database": ("DatabaseConnectionFailure", ""),
    "crash": ("ServiceDown", ""),
    "memory": ("HighMemoryUsage", ""),
    "restarts": ("RepeatedRestarts", ""),
}


def fixture_text(body: dict) -> str:
    # Normalize ephemeral Docker hostnames, including those in group keys.
    text = json.dumps(body, indent=2)
    text = re.sub(r"http://[0-9a-f]{12}:9090", "http://prometheus:9090", text)
    text = re.sub(r"http://[0-9a-f]{12}:9093", "http://alertmanager:9093", text)
    for item in body["alerts"]:
        container = item["labels"].get("container", "")
        if re.fullmatch("[0-9a-f]{12}", container):
            text = text.replace(container, "demo-container")
    return text + "\n"


def logs() -> list[dict]:
    output = shop.docker("compose", "-f", "../monitoring/compose.yaml", "logs",
                         "--no-log-prefix", "receiver")
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


def quiet() -> bool:
    with httpx.Client(base_url="http://127.0.0.1:9090/api/v1/", trust_env=False) as client:
        targets = client.get("targets").raise_for_status().json()["data"]["activeTargets"]
        return (len(targets) == 2 and all(t["health"] == "up" for t in targets)
                and not client.get("alerts").raise_for_status().json()["data"]["alerts"])


def wait_for(name: str, offset: int, resolved: bool) -> None:
    alert, route = CASES[name]
    expected = {alert}
    if name == "memory":
        expected.add("ServiceDown")
    deadline = time.monotonic() + 160
    while time.monotonic() < deadline:
        seen = set()
        pending = set()
        for body in logs()[offset:]:
            for item in body["alerts"]:
                labels = item["labels"]
                key = (item["fingerprint"], item["startsAt"])
                if item["status"] == "firing":
                    pending.add(key)
                elif key in pending:
                    pending.remove(key)
                else:
                    continue
                kind = labels["alertname"]
                if (kind in expected and labels.get("route", "") == route
                        and labels.get("instance") == "api:8000"):
                    seen.add(kind)
                    file = FIXTURES / f"{name}_{kind}_{item['status']}.json"
                    file.write_text(fixture_text(body), encoding="utf8")
        if seen == expected and (not resolved or (not pending and quiet())):
            print(name, "resolved" if resolved else "firing", sorted(seen))
            return
        time.sleep(2)
    raise RuntimeError(f"{name} expected {expected}, saw {seen}, outstanding {pending}")


def verify(name: str) -> None:
    shop.require(quiet(), "Wait for healthy targets and clear alerts")
    offset = len(logs())
    if name == "restarts":
        for _ in range(3):
            time.sleep(5)
            shop.compose("restart", "api")
            shop.compose("up", "-d", "--wait")
        wait_for(name, offset, False)
    else:
        try:
            shop.inject(name)
            wait_for(name, offset, False)
        finally:
            shop.reset("all")
    wait_for(name, offset, True)


if __name__ == "__main__":
    names = sys.argv[1:] or list(CASES)
    shop.require(all(n in CASES for n in names) and not shop.active(), "Check faults")
    subprocess.run([sys.executable, "scripts/controller.py", "status"], cwd=shop.ROOT, check=True)
    FIXTURES.mkdir(parents=True, exist_ok=True)
    traffic = subprocess.Popen([sys.executable, "scripts/traffic.py"], cwd=shop.ROOT)
    try:
        time.sleep(5)
        for case in names:
            verify(case)
            shop.require(traffic.poll() is None, "Traffic stopped")
    finally:
        traffic.terminate()
        traffic.wait()
