"""Durable restart intent. Never dispatch an existing intent again."""
import asyncio
import logging
import time

import httpx
from psycopg.types.json import Jsonb

from agent.core.config import Settings
from agent.dependencies import dependencies, healthy, connected
from agent.evidence.client import invoke
from agent.evidence.common import SERVICES
from agent.worker.db import connect
from agent.worker.queue import DB
from . import enabled
from .state import inspect, operation, transitioned
from .verify import verify

log = logging.getLogger(__name__)


def audit(db: DB, incident: int, event: str, **details: object) -> None:
    db.execute("""INSERT INTO audit_events(alert_id,incident_id,event_type,details)
        SELECT id,incident_id,%s,%s FROM alerts WHERE incident_id=%s ORDER BY id LIMIT 1""",
               ("execution_" + event, Jsonb(details), incident))


def finish(db: DB, incident: int, phase: str, result: dict) -> None:
    with db.transaction():
        db.execute("""UPDATE execution.runs SET phase=%s,result=%s,updated=clock_timestamp()
                      WHERE incident_id=%s""", (phase, Jsonb(result), incident))
        audit(db, incident, phase, **result)
        if phase != "verifying":
            db.execute("""UPDATE jobs SET status=%s,outcome=%s,completed_at=clock_timestamp()
                          WHERE incident_id=%s""",
                       ("completed" if phase == "verified" else "escalated",
                        result.get("reason", phase), incident))


async def database_available() -> bool:
    result = await asyncio.wait_for(invoke("database", {"check": "health"}), 6)
    return (result.get("status") == "ok" and not result.get("truncated")
            and connected(result["data"]))


def prepare(db: DB, incident: int) -> dict | None:
    with db.transaction():
        job = db.execute("""SELECT j.*,review_proposal_id(j) AS pid,i.status AS active
            FROM jobs j JOIN incidents i ON i.id=j.incident_id
            WHERE j.incident_id=%s AND j.status='awaiting_executor' FOR UPDATE OF j""",
                         (incident,)).fetchone()
        if not job or job["active"] == "resolved":
            # The worker confirms recovery for resolved, unexecuted handoffs.
            return None
        review = job["diagnosis_review"] or {}
        if not isinstance(review, dict):
            finish(db, incident, "failed", {"reason": "invalid_restart_proposal"})
            return None
        service = review.get("target")
        if (job["proposal_action"] != "real_restart" or job["active"] != "open"
                or job["executed_version"] is not None or job["proposal_version"] != job["revision"]
                or review.get("revision") != job["revision"] or review.get("action") != "restart"
                or review.get("rollback_image") is not None or not isinstance(service, str) or service not in SERVICES):
            finish(db, incident, "failed", {"reason": "invalid_restart_proposal"})
            return None
        routes = db.execute("""SELECT raw_payload->'labels'->>'route' AS route
                               FROM alerts WHERE incident_id=%s""", (incident,)).fetchall()
        try:
            required = dependencies(service, {r["route"] for r in routes if r["route"]})
        except ValueError:
            finish(db, incident, "failed", {"reason": "invalid_dependency"})
            return None
        # Lock in one order. The persistent reservation outlives this transaction.
        resources = sorted([service, *required])
        for name in resources:
            db.execute("SELECT pg_advisory_xact_lock(10,%s)", (list(SERVICES).index(name),))
        if db.execute("""SELECT incident_id FROM execution.runs
                         WHERE (service=ANY(%s) OR dependencies && %s::text[])
                         AND phase IN ('intent','verifying','unclear')""",
                      (resources, resources)).fetchone():
            finish(db, incident, "failed", {"reason": "service_locked"})
            return None
        try:
            snapshots = {}
            for name in required:
                snapshots[name] = inspect(name)
                available = healthy(snapshots[name])
                if available and name == "database":
                    available = asyncio.run(database_available())
                audit(db, incident, "dependency_checked", service=name, available=available)
                if not available:
                    finish(db, incident, "failed", {"reason": "dependency_unavailable", "dependency": name})
                    return None
            before = inspect(service)
            for name, initial in snapshots.items():
                if inspect(name) != initial:
                    finish(db, incident, "failed", {"reason": "dependency_changed", "dependency": name})
                    return None
        except Exception as exc:
            finish(db, incident, "failed", {"reason": "inspection_failed", "error": type(exc).__name__})
            return None
        verb = operation(before)
        if not verb or before != review.get("expected"):
            reason = "already_healthy" if before["health"] == "healthy" else "state_or_version_changed"
            finish(db, incident, "failed", {"reason": reason, "observed": before})
            return None
        used = db.execute("""UPDATE approvals a SET consumed_at=clock_timestamp() FROM jobs j
            WHERE j.incident_id=%s AND a.incident_id=j.incident_id AND a.revision=j.revision
              AND a.proposal_id=review_proposal_id(j) AND a.consumed_at IS NULL
              AND a.decision='approve' AND clock_timestamp()<j.proposal_expires_at
              AND EXISTS (SELECT FROM incidents WHERE id=j.incident_id AND status='open')
              AND EXISTS (SELECT FROM alerts WHERE incident_id=j.incident_id AND status='firing')""",
                          (incident,)).rowcount
        if not used:
            finish(db, incident, "failed", {"reason": "approval_invalid_or_expired"})
            return None
        db.execute("""INSERT INTO execution.runs(incident_id,revision,proposal_id,service,before_state,dependencies)
                      VALUES (%s,%s,%s,%s,%s,%s)""",
                   (incident, job["revision"], job["pid"], service, Jsonb(before), required))
        db.execute("UPDATE jobs SET executed_version=revision WHERE incident_id=%s", (incident,))
        audit(db, incident, "intent", proposal_id=job["pid"], verb=verb, before=before)
        return before


def dispatch(before: dict) -> None:
    verb = operation(before)
    if not enabled() or not verb or before["service"] not in SERVICES:
        raise ValueError("Execution denied")
    response = httpx.post(f"http://write-proxy:8000/{before['service']}/{verb}",
                          json=before, timeout=28, trust_env=False)
    if response.raise_for_status().json() != {"applied": True}:
        raise ValueError("Unknown proxy response")


def reconcile(db: DB, incident: int, before: dict, previous: dict | None,
              outcome: str) -> None:
    try:
        live = inspect(before["service"])
    except Exception as exc:
        finish(db, incident, "unclear", {"reason": "inspection_unavailable",
                                         "error": type(exc).__name__, "dispatch": outcome})
        return
    if not transitioned(before, live) or (previous and any(
            previous[k] != live[k] for k in ("started_at", "restarts"))):
        finish(db, incident, "unclear", {"reason": "ambiguous_transition", "observed": live,
                                         "dispatch": outcome})
        return
    finish(db, incident, "verifying", {"after": live, "dispatch": outcome})
    try:
        rows = db.execute("""SELECT DISTINCT raw_payload->'labels'->>'route' AS route
                             FROM alerts WHERE incident_id=%s""", (incident,)).fetchall()
        routes = {row["route"] for row in rows if row["route"]}
        result = verify(live, routes)
        result["routes"] = sorted(routes)
    except Exception as exc:
        result = {"verified": False, "error": type(exc).__name__}
    if not result["verified"]:
        result["reason"] = "verification_failed"
    result.update(after=live, dispatch=outcome)
    finish(db, incident, "verified" if result["verified"] else "failed", result)


def run_once(db: DB) -> bool:
    if not enabled():
        return False
    # Session ownership covers the external call. Durable rows survive a lost session.
    candidates = db.execute("""SELECT incident_id,0 AS priority FROM execution.runs WHERE phase IN ('intent','verifying')
        UNION ALL SELECT incident_id,1 FROM jobs j WHERE status='awaiting_executor'
          AND EXISTS (SELECT FROM incidents i WHERE i.id=j.incident_id AND i.status='open')
          AND NOT EXISTS (SELECT FROM execution.runs r WHERE r.incident_id=j.incident_id) ORDER BY priority,incident_id""").fetchall()
    for candidate in candidates:
        incident = candidate["incident_id"]
        if not db.execute("SELECT pg_try_advisory_lock(9,%s) AS ok", (incident,)).fetchone()["ok"]:
            continue
        try:
            run = db.execute("SELECT * FROM execution.runs WHERE incident_id=%s", (incident,)).fetchone()
            if run:
                if run["phase"] in ("intent", "verifying"):
                    reconcile(db, incident, run["before_state"], (run["result"] or {}).get("after"),
                              "recovered")
                return True
            before = prepare(db, incident)
            if before:
                try:
                    dispatch(before)
                    outcome = "accepted"
                except Exception as exc:
                    outcome = type(exc).__name__
                reconcile(db, incident, before, None, outcome)
            return True
        finally:
            if not db.closed:
                db.execute("SELECT pg_advisory_unlock(9,%s)", (incident,))
    return False


def main() -> None:
    settings = Settings()
    if not enabled() or settings.db_user != "agent_executor":
        raise SystemExit("Real executor disabled or incorrect database role")
    while True:
        try:
            with connect(settings) as db:
                if run_once(db):
                    continue
        except Exception as exc:
            log.error("Executor iteration failed (%s)", type(exc).__name__)
        time.sleep(settings.poll_seconds)


if __name__ == "__main__":
    main()
