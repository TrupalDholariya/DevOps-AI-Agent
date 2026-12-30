"""Local reviewer. Recording a decision never invokes the graph."""
import argparse
from getpass import getuser
import json
import os
import re

from agent.core.config import Settings
from agent.worker.db import connect
from agent.workflow.review import decide


def local_actor() -> str:
    try:
        return os.environ.get("REVIEWER_CLI_ACTOR") or getuser()
    except (KeyError, OSError):
        return "agent_reviewer"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["status", "approve", "reject"])
    parser.add_argument("incident", type=int)
    parser.add_argument("--revision", type=int)
    parser.add_argument("--proposal-id")
    parser.add_argument("--actor", default=local_actor())
    args = parser.parse_args()
    with connect(Settings()) as db:
        if args.command != "status":
            if not args.revision or not re.fullmatch("[a-f0-9]{64}", args.proposal_id or ""):
                parser.error("Supply --revision and --proposal-id from status")
            if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", args.actor):
                parser.error("Supply a valid reviewer name with --actor")
            if not decide(db, args.incident, args.revision, args.command,
                          proposal_id=args.proposal_id, actor=args.actor, source="cli"):
                parser.error("No matching undecided proposal")
        row = db.execute("""
            SELECT incident_id,status,revision,proposal_version,decision,outcome,
                   attempts,steps,executed_version,last_error,diagnosis_review,
                   review_proposal_id(j) AS proposal_id, proposal_expires_at,
                   CASE WHEN status IN ('running','waiting_approval') AND proposal_version=revision
                        THEN proposal_action END AS proposal
            FROM jobs j LEFT JOIN approvals USING(incident_id,revision)
            WHERE incident_id=%s
        """, (args.incident,)).fetchone()
        if not row:
            parser.error("Unknown incident")
        print(json.dumps(row, default=str))


if __name__ == "__main__":
    main()
