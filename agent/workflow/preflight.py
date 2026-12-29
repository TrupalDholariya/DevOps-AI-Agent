"""Bind a simulation to one observed container and recheck it after approval."""
import re
from datetime import datetime

from agent.diagnosis.action_policy import STATE_AGE
from agent.diagnosis.facts import ERROR, normalize, utc
from agent.evidence import client
from agent.worker.queue import DB, Claim, locked


def binding(rows: list[dict], target: str, revision: int, now: datetime,
            rollback: bool) -> dict | None:
    """Use the latest result, including failures. Never fall back to an older success."""
    samples = {}
    for row in rows:
        args = row["arguments"]
        if row["revision"] == revision and args.get("service") == target:
            samples[row["source"], args.get("kind", args.get("metric"))] = row

    def read(source: str, kind: str) -> dict:
        row = samples.get((source, kind), {})
        when = utc(row.get("observed_at"))
        if (row.get("status") != "ok" or row.get("truncated") or not when
                or not now - STATE_AGE <= when <= now or not isinstance(row.get("data"), dict)):
            return {}
        return row["data"]

    state = read("docker", "status")
    if (not re.fullmatch("[a-f0-9]{64}", str(state.get("container_id")))
            or not re.fullmatch("sha256:[a-f0-9]{64}", str(state.get("id")))
            or not utc(state.get("started_at")) or not state.get("status")):
        return None
    identity = {k: state.get(k) for k in ("container_id", "started_at", "finished_at",
                                          "status", "health", "exit", "oom", "restarts")}
    identity.update(service=target, image_id=state["id"])
    if rollback:
        if not read("metrics", "error_rate"):
            return None
        sample = samples["metrics", "error_rate"]
        data = normalize([sample], revision)["E1"].get("data", {})
        rates = data.get("http_5xx_percent")
        if not rates:
            return None
        identity["failing_routes"] = sorted(route for route, rate in rates.items() if rate > ERROR * 100)
    return identity


def bind_proposal(assessment: dict, rows: list[dict], revision: int, now: datetime) -> None:
    if assessment["action"] == "escalate":
        return
    target = assessment["target"]
    rollback = assessment["action"] == "rollback"
    expected = binding(rows, target, revision, now, rollback)
    if expected and rollback:
        images = [r["data"] for r in rows if r["revision"] == revision and r["source"] == "docker"
                  and r["arguments"] == {"service": target, "kind": "image"} and r["status"] == "ok"]
        if (not images or images[-1]["id"] != expected["image_id"]
                or utc(images[-1]["started_at"]) != utc(expected["started_at"])
                or expected["status"] != "running" or not expected["failing_routes"]):
            expected = None
    if expected is None:
        assessment.update(action="escalate", target=None, rollback_image=None,
                          reason="Cannot bind the action to a verified current service and image")
    else:
        assessment["expected"] = expected


async def sample_after_approval(db: DB, owner: Claim, state: dict) -> list[dict]:
    """Check ownership before I/O. The caller fences the final decision again under lock."""
    revision = state["revision"]
    approved = state.get("assessment") or {}
    with locked(db, owner) as job:
        if (job["executed_version"] is not None or job["revision"] != revision
                or job["incident_status"] != "open" or job["decision"] != "approve"
                or job["proposal_version"] != revision or job["diagnosis_review"] != approved
                or job["proposal_action"] != state["proposal"] or not approved.get("expected")):
            return []
        service = job["service"]
    target = approved["target"]
    # Check Docker last so identity and state come from one inspect immediately before use.
    calls = [("docker", {"service": target, "kind": "status"})]
    if approved["action"] == "rollback":
        calls.insert(0, ("metrics", {"service": target, "metric": "error_rate"}))
    rows = []
    for request in calls:
        if request not in client.plan(service):
            return []
        rows.extend(await client.collect(db, owner, revision, service, refresh=request))
    return rows
