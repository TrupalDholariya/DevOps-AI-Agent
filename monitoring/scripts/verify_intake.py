"""Exercise local ShopKart and verify durable intake without rewriting fixtures."""
import json
import subprocess
import sys
import time

import httpx

from verify import ROOT, quiet, shop


def query(sql: str) -> list:
    result = subprocess.check_output(
        ["docker", "compose", "exec", "-T", "agent-db", "psql", "-U", "postgres",
         "-d", "agent", "-At", "-c", sql], cwd=ROOT, text=True,
    )
    return json.loads(result)


def wait_for_state(baseline: list[int], resolved: bool) -> None:
    deadline = time.monotonic() + 150
    expected = ["resolved", "resolved", "cancelled"] if resolved else ["firing", "open", "pending"]
    while time.monotonic() < deadline:
        rows = query(f"""
            SELECT coalesce(json_agg(row_to_json(t)), '[]') FROM (
                SELECT a.raw_payload AS payload, a.delivery_count AS deliveries,
                       i.id AS incident, i.service, j.id AS job,
                       json_build_array(a.status,i.status,j.status) AS states,
                       (SELECT json_agg(event_type ORDER BY id) FROM audit_events
                        WHERE alert_id=a.id) AS events
                FROM alerts a JOIN incidents i ON i.id=a.incident_id
                JOIN jobs j ON j.incident_id=i.id WHERE i.id > {int(baseline[3])}
            ) t
        """)
        if len(rows) >= 2 and all(r["states"] == expected for r in rows) and (not resolved or quiet()):
            shop.require(len(rows) == 2 and totals()[:3] == [
                baseline[0] + 1, baseline[1] + 1, baseline[2] + 2
            ], "Expected two alerts, one new incident and one job")
            shop.require(len({(r["incident"], r["job"]) for r in rows}) == 1
                         and all(r["service"] == "payment" for r in rows), "Grouping mismatch")
            payloads = [r.pop("payload") for r in rows]
            print(rows, flush=True)
            labels = [p["labels"] for p in payloads]
            shop.require(all(l["alertname"] == "HighErrorRate" for l in labels)
                         and {(l["instance"], l["route"]) for l in labels} ==
                         {("api:8000", "/checkout"), ("payment:8000", "/pay")}, "Unexpected alerts")
            if resolved:
                events = [event for row in rows for event in row["events"]]
                shop.require(all(events.count(name) == 1 for name in (
                    "incident_opened", "alert_attached", "alert_resolved", "incident_resolved"
                )) and all(r["events"].count("duplicate") >= 2 for r in rows), "Audit mismatch")
            else:
                token = (ROOT / ".env.webhook").read_text().strip()
                with httpx.Client(trust_env=False) as client:
                    for _ in range(2):
                        response = client.post(
                            "http://127.0.0.1:8000/webhooks/alertmanager",
                            headers={"Authorization": f"Bearer {token}"},
                            json={"version": "4", "status": "firing", "alerts": payloads},
                        )
                        response.raise_for_status()
                        print("Replay ms", round(response.elapsed.total_seconds() * 1000, 1))
            return
        time.sleep(2)
    raise RuntimeError(f"Timeout waiting for {expected}")


def totals() -> list[int]:
    return query("""
        SELECT json_build_array(count(*), (SELECT count(*) FROM jobs),
                                (SELECT count(*) FROM alerts), coalesce(max(id),0))
        FROM incidents
    """)


def main() -> None:
    subprocess.run([sys.executable, "scripts/controller.py", "status"], cwd=shop.ROOT, check=True)
    shop.require(not shop.active() and quiet(), "Require healthy, idle local demo")
    httpx.get("http://127.0.0.1:8000/health", trust_env=False).raise_for_status()
    baseline = totals()
    traffic = subprocess.Popen([sys.executable, "scripts/traffic.py"], cwd=shop.ROOT)
    try:
        time.sleep(5)
        try:
            shop.inject("payment")
            wait_for_state(baseline, False)
        finally:
            if shop.active().get("name") == "payment":
                shop.reset("payment")
        wait_for_state(baseline, True)
    finally:
        traffic.terminate()
        traffic.wait()


if __name__ == "__main__":
    main()
