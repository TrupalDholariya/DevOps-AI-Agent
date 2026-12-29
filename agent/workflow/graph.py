"""No external actions. All decisions are re-read from PostgreSQL."""
import asyncio
import os
from typing import TypedDict

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt

from agent.worker.queue import DB, Claim, audit, locked


class State(TypedDict, total=False):
    incident: int
    symptom_service: str
    revision: int
    alerts: list[dict]
    evidence: list[dict]
    root_cause: str | None
    diagnosis: str
    proposal: str | None
    outcome: str


def build(db: DB, owner: Claim, saver: PostgresSaver, limit: int,
          *, verify_success: bool = True) -> CompiledStateGraph:
    def collect(state: State) -> dict:
        with locked(db, owner, limit) as job:
            alerts = db.execute("""
                SELECT id,status,raw_payload->'labels' AS labels FROM alerts
                WHERE incident_id=%s ORDER BY id
            """, (owner.incident,)).fetchall()
            if not alerts:
                raise ValueError("No evidence for incident")
        evidence = []
        if os.getenv("MCP_ENABLED") == "1":
            from agent.evidence.client import collect as gather
            evidence = asyncio.run(gather(db, owner, job["revision"], job["service"]))
        return dict(alerts=alerts, revision=job["revision"], symptom_service=job["service"],
                    evidence=evidence)

    def diagnose(state: State) -> dict:
        with locked(db, owner, limit):
            return dict(root_cause=None, diagnosis="Placeholder. Cause unconfirmed.")

    def propose(state: State) -> dict:
        with locked(db, owner, limit):
            active = any(a["status"] == "firing" for a in state["alerts"])
            return dict(proposal="simulate_restart" if active else None)

    def gate(state: State) -> Command:
        with locked(db, owner, limit) as job:
            if job["revision"] != state["revision"]:
                return Command(goto="collect")
            if job["executed_version"] is not None:
                return Command(goto="escalate", update={"outcome": "changed_after_execution",
                                                        "proposal": None})
            if job["incident_status"] == "resolved":
                return Command(goto="close", update={"proposal": None, "outcome": "self_resolved"})
            if not state["proposal"]:
                return Command(goto="escalate", update={"outcome": "inconsistent_evidence"})
            # Publish before interrupt so a concurrent decision survives queue release.
            if job["proposal_version"] != state["revision"]:
                db.execute("UPDATE jobs SET proposal_version=revision WHERE incident_id=%s",
                           (owner.incident,))
                audit(db, owner, "approval_requested", revision=state["revision"],
                      action=state["proposal"])
            return Command(goto="approval")

    def approval(state: State) -> Command:
        # This node restarts on resume. Never hold a transaction across interrupt().
        interrupt({"incident": owner.incident, "revision": state["revision"],
                   "proposal": state["proposal"]})
        with locked(db, owner, limit) as job:
            if job["revision"] != state["revision"] or job["incident_status"] == "resolved":
                return Command(goto="collect")
            if job["decision"] != "approve":
                return Command(goto="escalate", update={"outcome": "rejected_or_missing"})
            return Command(goto="execute")

    def execute(state: State) -> Command:
        with locked(db, owner, limit) as job:
            # The execution record and audit event commit together. On replay,
            # continue verification even if intake changed after execution.
            if job["executed_version"] is not None:
                return Command(goto="verify")
            if job["revision"] != state["revision"] or job["incident_status"] == "resolved":
                return Command(goto="collect")
            if (job["decision"] != "approve" or job["proposal_version"] != state["revision"]
                    or state["proposal"] != "simulate_restart"):
                return Command(goto="escalate", update={"outcome": "invalid_approval"})
            db.execute("UPDATE jobs SET executed_version=revision WHERE incident_id=%s",
                       (owner.incident,))
            audit(db, owner, "simulated_execution", revision=state["revision"],
                  action=state["proposal"])
            return Command(goto="verify")

    def verify(state: State) -> Command:
        with locked(db, owner, limit) as job:
            if not verify_success or job["revision"] != state["revision"]:
                return Command(goto="escalate", update={"outcome": "verification_failed_or_changed"})
            return Command(goto="close", update={"outcome": "simulated_success"})

    def finish(state: State) -> dict:
        with locked(db, owner, limit):
            return {"outcome": state["outcome"]}

    graph = StateGraph(State)
    for node in (collect, diagnose, propose, gate, approval, execute, verify):
        graph.add_node(node)
    graph.add_edge(START, "collect")
    graph.add_edge("collect", "diagnose")
    graph.add_edge("diagnose", "propose")
    graph.add_edge("propose", "gate")
    for name in ("close", "escalate"):
        graph.add_node(name, finish)
        graph.add_edge(name, END)
    return graph.compile(checkpointer=saver)
