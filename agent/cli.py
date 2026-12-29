"""Local reviewer. Recording a decision never invokes the graph."""
import argparse
import json

from agent.core.config import Settings
from agent.worker.db import connect
from agent.worker.queue import DB


def decide(db: DB, incident: int, revision: int, decision: str) -> bool:
    if decision not in {"approve", "reject"}:
        raise ValueError("Unknown decision")
    return bool(db.execute("""
        INSERT INTO approvals(incident_id,revision,decision)
        SELECT incident_id, revision, %s FROM jobs
        WHERE incident_id=%s AND status IN ('running','waiting_approval')
          AND proposal_version=revision AND revision=%s
        ON CONFLICT DO NOTHING
    """, (decision, incident, revision)).rowcount)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["status", "approve", "reject"])
    parser.add_argument("incident", type=int)
    parser.add_argument("--revision", type=int)
    args = parser.parse_args()
    with connect(Settings()) as db:
        if args.command != "status":
            if not args.revision:
                parser.error("Supply --revision from status")
            if not decide(db, args.incident, args.revision, args.command):
                parser.error("No matching undecided proposal")
        row = db.execute("""
            SELECT incident_id,status,revision,proposal_version,decision,outcome,
                   attempts,steps,executed_version,last_error,diagnosis_review,
                   CASE WHEN status IN ('running','waiting_approval') AND proposal_version=revision
                        THEN proposal_action END AS proposal
            FROM jobs LEFT JOIN approvals USING(incident_id,revision)
            WHERE incident_id=%s
        """, (args.incident,)).fetchone()
        if not row:
            parser.error("Unknown incident")
        print(json.dumps(row))


if __name__ == "__main__":
    main()
