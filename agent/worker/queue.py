"""One short claim transaction. Keep the session lock until the saver disconnects."""
import logging
from contextlib import contextmanager
from dataclasses import dataclass
from threading import Event, Thread
from typing import Iterator
from uuid import uuid4

from psycopg import Connection, Error
from psycopg.rows import DictRow
from psycopg.types.json import Jsonb

from agent.core.config import Settings
from agent.worker.db import connect

log = logging.getLogger(__name__)
DB = Connection[DictRow]


class LostClaim(RuntimeError):
    pass


class StepLimit(RuntimeError):
    pass


@dataclass(frozen=True)
class Claim:
    incident: int
    token: str
    recoveries: int


def claim(db: DB, worker: str, settings: Settings) -> Claim | None:
    token = uuid4().hex
    with db.transaction():
        after = 0
        while True:
            row = db.execute("""
                SELECT id,incident_id FROM jobs j WHERE id>%s AND (
                  status='pending' OR (status='running' AND lease_until <= now())
                  OR (status='waiting_approval' AND (
                    revision IS DISTINCT FROM proposal_version OR proposal_expires_at IS NULL
                    OR proposal_expires_at<=clock_timestamp() OR EXISTS (
                      SELECT FROM approvals a WHERE a.incident_id=j.incident_id
                        AND a.revision=j.proposal_version)))
                  OR (status='awaiting_executor' AND executed_version IS NULL AND EXISTS (
                      SELECT FROM incidents i WHERE i.id=j.incident_id AND i.status='resolved'))
                  OR (status='completed' AND outcome='simulated_success'
                      AND revision<>executed_version AND EXISTS (
                        SELECT FROM incidents i WHERE i.id=j.incident_id AND i.status='open')))
                ORDER BY id FOR UPDATE SKIP LOCKED LIMIT 1
            """, (after,)).fetchone()
            if not row:
                return None
            incident = row["incident_id"]
            # A stalled saver may still own this session lock. Skip to the next job.
            if db.execute("SELECT pg_try_advisory_lock(5,%s) AS ok",
                          (incident,)).fetchone()["ok"]:
                break
            after = row["id"]
        result = db.execute("""
            UPDATE jobs SET attempts=attempts+(status='running')::int,
              status='running', worker_id=%s, claim_token=%s, heartbeat_at=now(),
              completed_at=NULL, outcome=NULL,
              lease_until=now()+make_interval(secs=>%s)
            WHERE incident_id=%s RETURNING attempts
        """, (worker, token, settings.lease_seconds, incident)).fetchone()
        return Claim(incident, token, result["attempts"])


@contextmanager
def heartbeat(settings: Settings, owner: Claim) -> Iterator[None]:
    done = Event()

    def renew() -> None:
        try:
            with connect(settings) as conn:
                while not done.wait(settings.heartbeat_seconds):
                    if not conn.execute("""
                        UPDATE jobs SET heartbeat_at=now(),
                          lease_until=now()+make_interval(secs=>%s)
                        WHERE incident_id=%s AND claim_token=%s AND lease_until>now()
                    """, (settings.lease_seconds, owner.incident, owner.token)).rowcount:
                        return
        except Error as exc:
            log.error("Heartbeat stopped for %s (%s)", owner.incident, type(exc).__name__)

    thread = Thread(target=renew, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()


@contextmanager
def locked(db: DB, owner: Claim, limit: int | None = None) -> Iterator[DictRow]:
    """Serialize with intake's revision update and fence all worker writes."""
    with db.transaction():
        # Lock first, then read related tables using a fresh READ COMMITTED snapshot.
        db.execute("SELECT id FROM jobs WHERE incident_id=%s FOR UPDATE", (owner.incident,))
        job = db.execute("""
            SELECT j.*, i.service, i.status AS incident_status, a.decision, a.consumed_at,
              a.proposal_id AS decision_proposal_id, review_proposal_id(j) AS proposal_id,
              j.proposal_expires_at<=clock_timestamp() AS proposal_expired
            FROM jobs j JOIN incidents i ON i.id=j.incident_id
            LEFT JOIN approvals a ON a.incident_id=j.incident_id AND a.revision=j.proposal_version
            WHERE j.incident_id=%s AND claim_token=%s AND j.status='running'
              AND lease_until>clock_timestamp()
        """, (owner.incident, owner.token)).fetchone()
        if not job:
            raise LostClaim(owner.incident)
        if limit is not None:
            if job["steps"] >= limit:
                raise StepLimit(owner.incident)
            db.execute("UPDATE jobs SET steps=steps+1 WHERE incident_id=%s", (owner.incident,))
        yield job


def audit(db: DB, owner: Claim, event: str, **details: object) -> None:
    db.execute("""
        INSERT INTO audit_events(alert_id,incident_id,event_type,details)
        SELECT id,incident_id,%s,%s FROM alerts WHERE incident_id=%s ORDER BY id LIMIT 1
    """, (event, Jsonb(details), owner.incident))


def release(db: DB, owner: Claim, outcome: str | None, version: int | None = None) -> None:
    with locked(db, owner) as job:
        if outcome is None:
            status = "waiting_approval"
            if job["proposal_version"] != version:
                raise ValueError("Missing published proposal")
        elif outcome == "awaiting_executor":
            status = "awaiting_executor"
            audit(db, owner, "execution_requested", proposal_id=job["proposal_id"])
        else:
            status = "completed" if outcome in ("self_resolved", "simulated_success") else "escalated"
            audit(db, owner, "workflow_" + status, outcome=outcome)
        db.execute("""
            UPDATE jobs SET status=%s, outcome=%s, proposal_version=coalesce(%s,proposal_version),
              completed_at=CASE WHEN %s THEN now() END,
              claim_token=NULL, worker_id=NULL, lease_until=NULL
            WHERE incident_id=%s
        """, (status, outcome, version, status in ("completed", "escalated"), owner.incident))
