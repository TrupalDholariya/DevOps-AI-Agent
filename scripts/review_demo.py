"""Seed an isolated review database and run the normal worker with synthetic reads."""
import argparse
import json
import sys
from datetime import datetime, timezone
from time import monotonic, sleep

from agent.core.config import Settings
from agent.db.session import database
from agent.evidence import client
from agent.schemas.alertmanager import Notification
from agent.services.alert_intake import store
from agent.worker.db import connect
from agent.worker.main import main as worker

FINGERPRINT = "a8851cbd89ce39ec"


async def demo_read(source: str, args: dict) -> dict:
    if source == "docker" and args == {"service": "database", "kind": "status"}:
        return {"status": "ok", "data": {"status": "exited", "id": "sha256:" + "b" * 64,
                "container_id": "c" * 64, "started_at": "2025-01-01T00:00:00Z"}}
    if source == "docker" and args == {"service": "database", "kind": "logs"}:
        return {"status": "ok", "data": {"lines": ["Demo database process exited."]}}
    return {"status": "failed"}


def seed(settings: Settings, action: str) -> None:
    engine = database(settings)
    try:
        with connect(settings) as db:
            active = db.execute("""
                SELECT starts_at FROM alerts WHERE fingerprint=%s AND status='firing'
            """, (FINGERPRINT,)).fetchone()
            if action == "reset" and not active:
                print("The demo has no active alert.")
                return
            if action == "start" and not active:
                started = datetime.now(timezone.utc)
            else:
                started = active["starts_at"]
            status = "firing" if action == "start" else "resolved"
            store(engine, Notification.model_validate_json(json.dumps({
                "version": "4", "status": status, "alerts": [{
                    "status": status, "fingerprint": FINGERPRINT,
                    "labels": {"alertname": "DatabaseConnectionFailure", "instance": "approval-demo"},
                    "startsAt": started.isoformat(),
                    "endsAt": datetime.now(timezone.utc).isoformat() if status == "resolved"
                    else "0001-01-01T00:00:00Z",
                }],
            })))
            if action == "reset":
                print("Demo alert resolved. Run Start to create a fresh proposal.")
                return
            deadline = monotonic() + 30
            while monotonic() < deadline:
                row = db.execute("""
                    SELECT j.incident_id,j.status FROM jobs j JOIN alerts a USING(incident_id)
                    WHERE a.fingerprint=%s AND a.starts_at=%s
                """, (FINGERPRINT, started)).fetchone()
                if row["status"] == "waiting_approval":
                    print(f"Incident {row['incident_id']} is waiting for approval.")
                    return
                if row["status"] in ("completed", "escalated"):
                    raise RuntimeError("The demo incident already finished. Run Reset, then Start.")
                sleep(0.5)
            raise RuntimeError("The demo worker did not publish a proposal in time.")
    finally:
        engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["worker", "start", "reset"])
    action = parser.parse_args().action
    settings = Settings()
    if (settings.db_host, settings.db_name) != ("agent-db", "agent_review_demo"):
        raise SystemExit("The review demo requires its isolated Compose database.")
    if action == "worker":
        client.invoke = demo_read
        sys.argv = sys.argv[:1]
        worker()
    else:
        seed(settings, action)
