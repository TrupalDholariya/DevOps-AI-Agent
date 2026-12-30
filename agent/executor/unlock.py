"""Human-only release tool. No connection to the write network."""
import argparse
import json

from psycopg.types.json import Jsonb

from agent.core.config import Settings
from agent.worker.db import connect
from agent.worker.queue import DB
from .state import inspect


def release(db: DB, incident: int, actor: str) -> None:
    run = db.execute("SELECT service FROM execution.runs WHERE incident_id=%s AND phase='unclear'",
                     (incident,)).fetchone()
    if not run:
        raise ValueError("No unclear execution")
    live = inspect(run["service"])
    print(json.dumps(live, indent=2))
    if input(f"Type RELEASE {incident} to unlock without retrying: ") != f"RELEASE {incident}":
        return
    if live != inspect(run["service"]):
        raise RuntimeError("State changed during inspection")
    db.execute("SELECT execution.release_lock(%s,%s,%s)", (incident, actor, Jsonb(live)))
    print("Released. Incident remains escalated.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("incident", type=int)
    parser.add_argument("--actor", required=True)
    args = parser.parse_args()
    with connect(Settings()) as connection:
        release(connection, args.incident, args.actor)
