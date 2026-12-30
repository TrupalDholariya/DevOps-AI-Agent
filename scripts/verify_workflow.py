"""Local-only restart demonstration using synthetic alerts and a simulated action."""
import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from secrets import token_hex
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]


def compose(*args: str) -> str:
    return subprocess.check_output(["docker", "compose", *args], cwd=ROOT, text=True).strip()


def sql(query: str) -> str:
    return compose("exec", "-T", "agent-db", "psql", "-U", "postgres", "-d", "agent",
                   "-At", "-v", "ON_ERROR_STOP=1", "-c", query)


def notify(alert: dict) -> None:
    token = (ROOT / ".env.webhook").read_text().strip()
    body = {"version": "4", "status": alert["status"], "alerts": [alert]}
    request = Request("http://127.0.0.1:8000/webhooks/alertmanager",
                      data=json.dumps(body).encode(),
                      headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    with build_opener(ProxyHandler({})).open(request, timeout=10) as response:
        if response.status != 200:
            raise RuntimeError("Local intake failed")


def wait_for(incident: int, status: str) -> dict:
    for _ in range(30):
        row = json.loads(sql(f"SELECT row_to_json(t) FROM (SELECT status,revision,outcome,"
                             f"executed_version,steps FROM jobs WHERE incident_id={incident}) t"))
        if row["status"] == status:
            print(incident, row, flush=True)
            return row
        time.sleep(1)
    raise RuntimeError(f"Expected {status}, last result {row}")


def main() -> None:
    if "worker" not in compose("ps", "--services", "--status", "running").splitlines():
        raise RuntimeError("Start the local worker first")
    key = token_hex(8)
    alert = {"fingerprint": key, "status": "firing",
             "labels": {"alertname": "WorkflowDemo", "instance": "demo-" + key},
             "startsAt": datetime.now(timezone.utc).isoformat(),
             "endsAt": "0001-01-01T00:00:00Z"}
    notify(alert)
    try:
        incident = int(sql(f"SELECT incident_id FROM alerts WHERE fingerprint='{key}'"))
        version = wait_for(incident, "waiting_approval")["revision"]
        compose("stop", "worker")
        try:
            status = json.loads(compose("run", "--rm", "review", "status", str(incident)))
            result = compose("run", "--rm", "review", "approve", str(incident),
                             "--revision", str(version), "--proposal-id", status["proposal_id"])
            print("Offline decision", result, flush=True)
            if json.loads(result)["executed_version"] is not None:
                raise RuntimeError("Unexpected execution before restart")
        finally:
            compose("start", "worker")
        row = wait_for(incident, "completed")
        if row["outcome"] != "simulated_success" or row["executed_version"] != version:
            raise RuntimeError("Expected simulated success")
        counts = sql(f"SELECT count(*) FILTER (WHERE event_type='approval_requested'),"
                     f"count(*) FILTER (WHERE event_type='approval_decided'),"
                     f"count(*) FILTER (WHERE event_type='simulated_execution') "
                     f"FROM audit_events WHERE incident_id={incident}")
        if counts != "1|1|1":
            raise RuntimeError(f"Unexpected audit counts {counts}")
        print("One request, one decision, one simulated execution.")
    finally:
        notify(dict(alert, status="resolved", endsAt=datetime.now(timezone.utc).isoformat()))


if __name__ == "__main__":
    main()
