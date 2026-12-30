"""Approval checks shared by the worker, reviewer API, and CLI."""
from typing import Literal

from agent.worker.queue import DB

Decision = Literal["approve", "reject"]
Source = Literal["page", "api", "cli"]


def display(service: str, state: dict) -> dict:
    """Use the bounded evidence already collected and redacted by the worker."""
    risk = {
        "simulate_restart": "A real restart could interrupt in-flight requests and briefly reduce availability.",
        "simulate_rollback": "A real rollback could interrupt requests and restore older application behavior.",
    }
    return {
        "service": service, "alerts": state["alerts"], "evidence": state["evidence"],
        "risk": risk[state["proposal"]],
    }


def pending(db: DB) -> list[dict]:
    return db.execute("""
        SELECT j.incident_id,j.proposal_version AS revision,j.proposal_action AS action,
               review_proposal_id(j) AS proposal_id,j.proposal_expires_at AS expires_at,
               j.diagnosis_review AS assessment,j.proposal_display AS display
        FROM jobs j
        WHERE j.status IN ('running','waiting_approval') AND j.revision=j.proposal_version
          AND j.executed_version IS NULL AND j.proposal_expires_at>clock_timestamp()
          AND j.proposal_display IS NOT NULL
          AND j.proposal_action IN ('simulate_restart','simulate_rollback')
          AND NOT EXISTS (SELECT FROM approvals a WHERE a.incident_id=j.incident_id
                          AND a.revision=j.revision)
        ORDER BY j.incident_id
    """).fetchall()


def decide(db: DB, incident: int, revision: int, decision: Decision, *,
           proposal_id: str, actor: str, source: Source) -> bool:
    """Write through the same job-locking trigger for every reviewer entry point."""
    if decision not in {"approve", "reject"}:
        raise ValueError("Unknown decision")
    return bool(db.execute("""
        INSERT INTO approvals(incident_id,revision,decision,proposal_id,actor,source)
        SELECT j.incident_id,j.revision,%s,%s,%s,%s
        FROM jobs j
        WHERE j.incident_id=%s AND j.revision=%s AND j.proposal_version=j.revision
          AND j.status IN ('running','waiting_approval')
        ON CONFLICT DO NOTHING
    """, (decision, proposal_id, actor, source, incident, revision)).rowcount)


def failure(job: dict) -> str | None:
    if (job["decision"] == "reject" and job["proposal_id"]
            and job["decision_proposal_id"] == job["proposal_id"]):
        return "rejected_or_missing"
    if job["proposal_expired"]:
        return "approval_expired"
    if not job["proposal_id"]:
        return "invalid_approval"
    return None


def authorized(job: dict, state: dict) -> bool:
    return (
        failure(job) is None and job["decision"] == "approve"
        and job["decision_proposal_id"] == job["proposal_id"] and job["consumed_at"] is None
        and job["proposal_version"] == job["revision"] == state["revision"]
        and job["incident_status"] == "open"
        and state["proposal"] in ("simulate_restart", "simulate_rollback")
        and job["proposal_action"] == state["proposal"]
        and job["diagnosis_review"] == state.get("assessment")
        and job["proposal_display"] == display(job["service"], state)
    )


def consume(db: DB, job: dict) -> bool:
    # The caller holds the job lock. Use the database clock again after live I/O.
    return bool(db.execute("""
        WITH checked AS (SELECT clock_timestamp() AS at)
        UPDATE approvals a SET consumed_at=checked.at
        FROM jobs j, checked
        WHERE j.incident_id=%s AND a.incident_id=j.incident_id
          AND a.revision=j.revision AND a.proposal_id=%s
          AND a.decision='approve' AND a.consumed_at IS NULL
          AND checked.at<j.proposal_expires_at
    """, (job["incident_id"], job["proposal_id"])).rowcount)
