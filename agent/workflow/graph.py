"""The worker hands real restarts to the isolated executor."""
import asyncio
import os
import time
from datetime import datetime, timezone
from typing import TypedDict
from psycopg.types.json import Jsonb

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt

from agent.worker.queue import DB, Claim, audit, locked
from agent.diagnosis.action_policy import review
from agent.diagnosis.facts import normalize
from agent.diagnosis.groq import Groq, Quota
from agent.diagnosis.provider import Fake, Options, Reply
from agent.diagnosis.service import Diagnosis, fallback, investigate
from .recovery import confirm
from .preflight import bind_proposal, binding, sample_after_approval
from .review import authorized, display, failure, simulation_valid
from agent.executor import enabled


class State(TypedDict, total=False):
    incident: int
    symptom_service: str
    revision: int
    alerts: list[dict]
    evidence: list[dict]
    root_cause: str | None
    diagnosis: dict
    assessment: dict
    proposal: str | None
    outcome: str


def build(db: DB, owner: Claim, saver: PostgresSaver, limit: int,
          *, verify_success: bool = True) -> CompiledStateGraph:
    def collect(state: State) -> dict:
        with locked(db, owner, limit) as job:
            alerts = db.execute("""
                SELECT id,status,raw_payload->'labels' AS labels, starts_at, ends_at FROM alerts
                WHERE incident_id=%s ORDER BY id
            """, (owner.incident,)).fetchall()
            if not alerts:
                raise ValueError("No evidence for incident")
            for alert in alerts:
                for field in ("starts_at", "ends_at"):
                    if alert[field]:
                        alert[field] = alert[field].astimezone(timezone.utc).isoformat()
        evidence = []
        if job["incident_status"] == "open" and os.getenv("MCP_ENABLED") == "1":
            from agent.evidence.client import collect as gather
            evidence = asyncio.run(gather(db, owner, job["revision"], job["service"]))
        return dict(alerts=alerts, revision=job["revision"], symptom_service=job["service"],
                    evidence=evidence)

    def diagnose(state: State) -> dict:
        revision = state["revision"]
        mode = os.getenv("MODEL_PROVIDER", "disabled")
        options = Options()
        started = time.monotonic()
        with locked(db, owner, limit) as job:
            if job["revision"] != revision or job["incident_status"] == "resolved":
                return dict(root_cause=None, diagnosis=fallback("inactive").model_dump(), assessment={})
            audit(db, owner, "diagnosis_started", revision=revision, provider=mode,
                  model=options.model_name if mode == "groq" else None)

        def record(event: dict) -> None:
            with locked(db, owner):
                audit(db, owner, "diagnosis_call", revision=revision, details=event)

        rows = list(state["evidence"])
        start = min((a["starts_at"] for a in state["alerts"] if a.get("starts_at")), default=None)
        evidence = normalize(rows, revision, start)

        async def refresh(key: str, remaining: float) -> dict:
            from agent.evidence.client import collect as gather

            with locked(db, owner) as current:
                if current["revision"] != revision or current["incident_status"] != "open":
                    return {}
            original = rows[int(key[1:]) - 1]
            request = original["source"], original["arguments"]
            rows.extend(await gather(db, owner, revision, current["service"],
                                     refresh=request, seconds=remaining))
            new_id = f"E{len(rows)}"
            data = normalize(rows, revision, start)
            if new_id not in data or data[new_id].get("unavailable"):
                return {}
            return {new_id: data[new_id]}

        result = fallback("provider_disabled")
        if mode == "fake":
            sample = fallback("offline")
            for key, fact in evidence.items():
                if fact["kind"] == "status" and not fact.get("unavailable"):
                    sample = Diagnosis(status="diagnosed", root_cause="Simulated incident",
                                       evidence_for=[key], evidence_against=[],
                                       proposed_action="restart", target_service=fact["target"],
                                       reasoning_summary="Offline simulation")
                    break
            provider = Fake(Reply(sample.model_dump_json()))
        elif mode == "groq":
            provider = Groq(options, Quota())
        if mode in ("fake", "groq"):
            reader = refresh if os.getenv("MCP_ENABLED") == "1" else None
            result = asyncio.run(investigate(provider, evidence, options, record, reader))
        now = datetime.now(timezone.utc)
        routes = {a["labels"]["route"] for a in state["alerts"] if a["labels"].get("route")}
        assessment = review(result, normalize(rows, revision, start), rows, now, routes=routes)
        bind_proposal(assessment, rows, revision, now)
        assessment.update(revision=revision, model=result.model_dump())
        with locked(db, owner):
            audit(db, owner, "diagnosis_finished", revision=revision,
                  duration_ms=int((time.monotonic() - started) * 1000),
                  action=assessment["action"], model_action=result.proposed_action, status=result.status,
                  supporting=result.evidence_for, opposing=result.evidence_against,
                  reason=assessment["reason"], target=assessment["target"])
        return dict(root_cause=result.root_cause, diagnosis=result.model_dump(), evidence=rows,
                    assessment=assessment)

    def propose(state: State) -> dict:
        with locked(db, owner, limit):
            active = any(a["status"] == "firing" for a in state["alerts"])
            action = state.get("assessment", {}).get("action")
            if enabled():
                return dict(proposal="real_restart" if active and action == "restart" else None)
            return dict(proposal="simulate_" + action if active and action in ("restart", "rollback") else None)

    def gate(state: State) -> Command:
        # Only read after resolution, outside the job transaction. Fence the result below.
        confirmed = False
        if (all(a["status"] == "resolved" for a in state["alerts"])
                and os.getenv("MCP_ENABLED") == "1"):
            confirmed = asyncio.run(confirm(db, owner, state["symptom_service"], state["alerts"]))
        with locked(db, owner, limit) as job:
            if job["revision"] != state["revision"]:
                return Command(goto="collect")
            if job["executed_version"] is not None:
                return Command(goto="escalate", update={"outcome": "changed_after_execution",
                                                        "proposal": None})
            if job["incident_status"] == "resolved":
                outcome = "self_resolved" if confirmed else "resolution_unconfirmed"
                audit(db, owner, "resolution_checked", confirmed=confirmed, revision=job["revision"])
                return Command(goto="close" if confirmed else "escalate",
                               update={"proposal": None, "outcome": outcome})
            assessment = state.get("assessment")
            if enabled() and assessment and assessment.get("model", {}).get("proposed_action") == "rollback":
                reason = "Rollback unavailable: deployment history and rollback execution are deferred"
                db.execute("UPDATE jobs SET diagnosis_review=%s WHERE incident_id=%s",
                           (Jsonb(dict(assessment, action="escalate", reason=reason)), owner.incident))
                audit(db, owner, "rollback_deferred", reason=reason)
                return Command(goto="escalate", update={"outcome": "rollback_requires_deployment_history"})
            if not state["proposal"] or not assessment:
                db.execute("UPDATE jobs SET diagnosis_review=%s WHERE incident_id=%s",
                           (Jsonb(assessment), owner.incident))
                return Command(goto="escalate", update={"outcome": "diagnosis_escalated"})
            # Publish before interrupt so a concurrent decision survives queue release.
            shown = display(job["service"], state)
            if job["proposal_version"] != state["revision"]:
                published = db.execute("""UPDATE jobs j SET proposal_version=revision, proposal_action=%s,
                           diagnosis_review=%s, proposal_display=%s,
                           proposal_expires_at=clock_timestamp()+interval '30 minutes'
                           WHERE incident_id=%s
                           RETURNING review_proposal_id(j) AS proposal_id, proposal_expires_at""",
                           (state["proposal"], Jsonb(assessment), Jsonb(shown), owner.incident)).fetchone()
                audit(db, owner, "approval_requested", revision=state["revision"],
                      action=state["proposal"], target=assessment["target"], image=assessment["rollback_image"],
                      proposal_id=published["proposal_id"], expires_at=published["proposal_expires_at"].isoformat())
            elif (job["proposal_action"] != state["proposal"] or job["diagnosis_review"] != assessment
                  or job["proposal_display"] != shown):
                return Command(goto="escalate", update={"outcome": "proposal_changed"})
            return Command(goto="approval")

    def approval(state: State) -> Command:
        # This node restarts on resume. Never hold a transaction across interrupt().
        interrupt({"incident": owner.incident, "revision": state["revision"],
                   "proposal": state["proposal"], "assessment": state.get("assessment")})
        with locked(db, owner, limit) as job:
            reason = failure(job)
            if job["proposal_version"] == state["revision"] and reason in (
                    "rejected_or_missing", "approval_expired"):
                return Command(goto="escalate", update={"outcome": reason})
            if job["revision"] != state["revision"] or job["incident_status"] == "resolved":
                return Command(goto="collect")
            if not authorized(job, state):
                return Command(goto="escalate", update={"outcome": reason or "invalid_approval"})
            return Command(goto="execute")

    def execute(state: State) -> Command:
        if state["proposal"] == "real_restart":
            with locked(db, owner, limit) as job:
                if job["incident_status"] == "resolved":
                    return Command(goto="collect")
                if not enabled() or not authorized(job, state):
                    return Command(goto="escalate", update={"outcome": "invalid_real_approval"})
                return Command(goto="handoff", update={"outcome": "awaiting_executor"})
        fresh = (asyncio.run(sample_after_approval(db, owner, state))
                 if os.getenv("MCP_ENABLED") == "1" else [])
        with locked(db, owner, limit) as job:
            # The execution record and audit event commit together. On replay,
            # continue verification even if intake changed after execution.
            if job["executed_version"] is not None:
                return Command(goto="verify")
            if job["proposal_version"] == state["revision"] and failure(job) == "approval_expired":
                return Command(goto="escalate", update={"outcome": "approval_expired"})
            if job["revision"] != state["revision"] or job["incident_status"] == "resolved":
                return Command(goto="collect")
            if not authorized(job, state):
                return Command(goto="escalate", update={"outcome": "invalid_approval"})
            approved = state["assessment"]
            current = binding(fresh, approved["target"], state["revision"], datetime.now(timezone.utc),
                              approved["action"] == "rollback")
            audit(db, owner, "approval_rechecked", revision=state["revision"], current=current,
                  observed_at=[r["observed_at"] for r in fresh])
            if not current or not approved.get("expected"):
                return Command(goto="escalate", update={"outcome": "live_check_unavailable"})
            if current != approved["expected"]:
                db.execute("UPDATE jobs SET revision=revision+1 WHERE incident_id=%s", (owner.incident,))
                audit(db, owner, "approval_invalidated", revision=state["revision"],
                      reason="live_evidence_changed")
                return Command(goto="collect", update={"proposal": None})
            if not simulation_valid(db, job):
                return Command(goto="escalate", update={"outcome": "approval_expired"})
            db.execute("UPDATE jobs SET executed_version=revision WHERE incident_id=%s",
                       (owner.incident,))
            audit(db, owner, "simulated_execution", revision=state["revision"],
                  action=state["proposal"], target=state["assessment"]["target"],
                  image=state["assessment"]["rollback_image"], proposal_id=job["proposal_id"])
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
    for name in ("close", "escalate", "handoff"):
        graph.add_node(name, finish)
        graph.add_edge(name, END)
    return graph.compile(checkpointer=saver)
