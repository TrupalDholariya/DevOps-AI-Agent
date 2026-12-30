import argparse
import logging
import logging.config
import time
from uuid import uuid4

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.errors import GraphRecursionError
from langgraph.types import Command

from agent.core.config import Settings
from agent.core.logging import logging_config
from agent.worker.db import connect
from agent.worker.queue import DB, Claim, LostClaim, StepLimit, claim, heartbeat, locked, release
from agent.workflow.graph import build

log = logging.getLogger(__name__)


def run_graph(db: DB, checkpoints: DB, owner: Claim, settings: Settings,
              *, verify_success: bool = True) -> None:
    graph = build(db, owner, PostgresSaver(checkpoints), settings.total_steps,
                  verify_success=verify_success)
    config = {"configurable": {"thread_id": f"incident-{owner.incident}"},
              "recursion_limit": settings.step_limit}
    saved = graph.get_state(config)
    revisit = False
    if not saved.next and saved.values.get("outcome") == "simulated_success":
        with locked(db, owner) as job:
            revisit = job["revision"] != saved.values["revision"] and job["incident_status"] == "open"
    if not saved.next and saved.values.get("outcome") == "awaiting_executor":
        with locked(db, owner) as job:
            revisit = job["executed_version"] is None and job["incident_status"] == "resolved"
    if not saved.values or revisit:
        start = {"incident": owner.incident}
    elif saved.interrupts:
        with locked(db, owner) as job:
            unchanged = job["revision"] == saved.values["revision"]
            waiting = unchanged and job["proposal_id"] and not job["proposal_expired"] and not job["decision"]
        if waiting:
            # Crash between persisting the interrupt and releasing the claim.
            release(db, owner, None, saved.values["revision"])
            return
        start = Command(resume=True)  # Wake only. Never trust this as a decision.
    else:
        start = None  # Continue an unfinished step from its last durable checkpoint.
    if not saved.values or saved.next or revisit:
        graph.invoke(start, config, durability="sync")
        saved = graph.get_state(config)
    if saved.interrupts:
        release(db, owner, None, saved.values["revision"])
    elif saved.next or not saved.values.get("outcome"):
        release(db, owner, "uncertain_state")
    else:
        release(db, owner, saved.values["outcome"])


def run_once(settings: Settings, worker: str, *, verify_success: bool = True) -> bool:
    if settings.db_user != "agent_worker":
        raise ValueError("Worker requires the agent_worker role")
    if settings.heartbeat_seconds >= settings.lease_seconds:
        raise ValueError("Heartbeat interval must be shorter than lease")
    with connect(settings) as checkpoints:
        owner = claim(checkpoints, worker, settings)
        if not owner:
            return False
        log.info("Claimed incident %s, recovery %s", owner.incident, owner.recoveries)
        with connect(settings) as db, heartbeat(settings, owner):
            try:
                if owner.recoveries > settings.max_recoveries:
                    release(db, owner, "recovery_limit")
                else:
                    run_graph(db, checkpoints, owner, settings, verify_success=verify_success)
            except (StepLimit, GraphRecursionError):
                release(db, owner, "step_limit")
            except LostClaim:
                raise
            except Exception as exc:
                # Preserve checkpoints and expire ownership. Never log untrusted payloads.
                if not db.closed:
                    db.execute("""
                        UPDATE jobs SET last_error=%s,lease_until=now()
                        WHERE incident_id=%s AND claim_token=%s
                    """, (type(exc).__name__, owner.incident, owner.token))
                raise
        return True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    logging.config.dictConfig(logging_config(settings.log_level))
    worker = uuid4().hex
    while True:
        try:
            busy = run_once(settings, worker)
        except Exception as exc:
            log.error("Worker iteration failed (%s)", type(exc).__name__)
            if args.once:
                raise
            busy = False
        if args.once:
            return
        if not busy:
            time.sleep(settings.poll_seconds)


if __name__ == "__main__":
    main()
