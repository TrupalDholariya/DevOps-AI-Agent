"""Exercise live local alerts and check worker audit completion before resetting faults."""
import re
import subprocess
import sys
import time

import httpx

from verify import CASES, ROOT, quiet, shop
from verify_intake import query


def check_disclosure() -> None:
    """Check current containers without printing any environment values or logs."""
    marker = re.compile(
        r"(?i)payment_failure|search_delay|report_memory|unsupported shipping_region|"
        r"\b(?:injected[_ -]?fault|fault|scenario|chaos|fault_name|fault_type)\b|"
        r"shopkart_(?:fault|scenario)|bad-release|SK_(?:DELAY|MEMORY|PAYMENT|REGION)"
    )
    for service in ("api", "payment", "db"):
        container = f"shopkart-local-{service}-1"
        settings = shop.docker("inspect", "-f", "{{json .Config}}", container)
        logs = subprocess.check_output(["docker", "logs", "--tail", "100", container],
                                       stderr=subprocess.STDOUT).decode(errors="replace")
        shop.require(not marker.search(settings), f"Fault marker in {service} settings")
        shop.require(not marker.search(logs), f"Fault marker in {service} logs")
    response = httpx.get("http://127.0.0.1:9090/api/v1/series", trust_env=False,
                         params={"match[]": '{job="shopkart"}', "start": time.time() - 90})
    series = response.raise_for_status().json()["data"]
    shop.require(bool(series) and not marker.search(str(series)), "Missing metrics or fault marker")


def wait_until(predicate, seconds: int = 180) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(2)
    raise TimeoutError(predicate.__name__)


def verify(name: str) -> None:
    wait_until(quiet)
    baseline = int(query("SELECT coalesce(max(id),0) FROM alerts"))
    alert, route = CASES[name]

    def collected() -> bool:
        # Values come exclusively from CASES and a numeric local database ID.
        ids = query(f"""
            SELECT coalesce(json_agg(DISTINCT a.incident_id), '[]') FROM alerts a
            JOIN jobs j ON j.incident_id=a.incident_id
            WHERE a.id>{baseline} AND a.raw_payload->'labels'->>'alertname'='{alert}'
            AND coalesce(a.raw_payload->'labels'->>'route','')='{route}'
            AND j.status='waiting_approval'
            AND (SELECT count(DISTINCT e.details->>'source') FROM audit_events e
                 WHERE e.incident_id=a.incident_id AND e.event_type='evidence_finished'
                 AND e.details->>'status'='ok' AND e.details->>'source'<>'github'
                 AND (e.details->>'revision')::int=j.revision)=3
        """)
        if ids:
            print(name, "incident", ids, flush=True)
            check_disclosure()
            check = ROOT / "monitoring/scripts/check_checkpoint.py"
            subprocess.run(["docker", "compose", "exec", "-T", "worker", "python", "-",
                            f"{name}={int(ids[0])}"], cwd=ROOT, input=check.read_bytes(), check=True)
        return bool(ids)

    try:
        if name == "restarts":
            for _ in range(3):
                time.sleep(5)
                shop.compose("restart", "api")
                shop.compose("up", "-d", "--wait")
        else:
            shop.inject(name)
        wait_until(collected)
    finally:
        if name != "restarts":
            shop.reset("all")
    wait_until(quiet)


if __name__ == "__main__":
    cases = sys.argv[1:] or list(CASES)
    shop.require(all(n in CASES for n in cases) and not shop.active() and quiet(), "Require idle local demo")
    subprocess.run([sys.executable, "scripts/controller.py", "status"], cwd=shop.ROOT, check=True)
    check_disclosure()
    subprocess.run(["docker", "compose", "--profile", "evidence", "exec", "-T", "db-reader",
                    "python", "-"], cwd=ROOT, check=True,
                   input=(ROOT / "monitoring/scripts/check_reader.py").read_bytes())
    traffic = subprocess.Popen([sys.executable, "scripts/traffic.py"], cwd=shop.ROOT)
    try:
        time.sleep(5)
        for case in cases:
            verify(case)
            shop.require(traffic.poll() is None, "Traffic stopped")
    finally:
        traffic.terminate()
        traffic.wait()
