"""Validate the proposal against worker observations independently of generated text."""
from datetime import datetime, timedelta
import re

from agent.dependencies import connected, dependencies, healthy
from .facts import ERROR, WINDOW, observations, utc
from .service import Diagnosis

RECENT = timedelta(minutes=30)
STATE_AGE = timedelta(seconds=120)


def rollback(facts: dict, rows: list[dict], cited: set[str], now: datetime) -> tuple[str | None, str | None]:
    images = [key for key, f in facts.items() if f["source"] == "docker" and f["kind"] == "image"]
    if len(images) < 2:
        return "No verified previous deployed image for this service", None
    old, new = images[-2:]

    def sample(key: str) -> dict:
        return rows[int(key[1:]) - 1]

    def complete(key: str) -> bool:
        return not facts[key].get("truncated") and not facts[key].get("unavailable")

    if not all(complete(key) for key in (old, new)):
        return "Incomplete deployment evidence", None
    statuses = [k for k, f in facts.items() if f["source"] == "docker" and f["kind"] == "status"]
    if statuses:
        latest = facts[statuses[-1]].get("data", {})
        if not complete(statuses[-1]) or latest.get("container_state") != "running":
            return "Cannot verify that the service is running the proposed release", None
    previous, current = (sample(key)["data"].get("id") for key in (old, new))
    if previous == current or not all(re.fullmatch(r"sha256:[a-f0-9]{64}", str(v)) for v in (previous, current)):
        return "No verified change between immutable image IDs", None
    before, after = (utc(sample(key).get("observed_at")) for key in (old, new))
    if not before or not after or not now - RECENT <= before < after <= now:
        return "Missing or stale deployment timestamps", None
    prior_start, current_start = (utc(facts[key]["data"]["started_at"]) for key in (old, new))
    if (not all(facts[key]["data"]["running"] is True for key in (old, new))
            or not prior_start or not current_start or not prior_start <= before < current_start <= after):
        return "No verified running versions bracketing the deployment", None
    if not {old, new} <= cited:
        return "Deployment evidence was not cited", None
    rates = [k for k, f in facts.items() if f["source"] == "metrics" and f["kind"] == "error_rate"]
    if len(rates) >= 2:
        baseline, recent = rates[-2:]
        first, last = (utc(sample(key).get("observed_at")) for key in (baseline, recent))
        if (first and last and now - RECENT <= first <= before
                and after + timedelta(seconds=WINDOW) <= last <= now
                and {baseline, recent} <= cited and complete(baseline) and complete(recent)):
            low, high = (facts[key]["data"]["http_5xx_percent"] for key in (baseline, recent))
            if any(route and route != "max" and route in low and low[route] <= ERROR * 100 < value
                   for route, value in high.items()):
                return None, previous
    return "No matching same-route error increase across the deployment", None


def dependency_failure(target: str, routes: set[str], facts: dict, rows: list[dict],
                       now: datetime) -> str | None:
    try:
        required = dependencies(target, routes)
    except ValueError:
        return "Unknown or cyclic dependency"

    def valid(key: str) -> bool:
        row = rows[int(key[1:]) - 1]
        when = utc(row.get("observed_at"))
        return bool(when and now - STATE_AGE <= when <= now and row.get("status") == "ok"
                    and not row.get("truncated") and not facts[key].get("unavailable"))

    for service in required:
        states = [k for k, f in facts.items() if f["target"] == service
                  and f["source"] == "docker" and f["kind"] == "status"]
        if not states or not valid(states[-1]) or not healthy(rows[int(states[-1][1:])-1]["data"]):
            return f"Required dependency {service} is down or its health is unknown"
        if service == "database":
            probes = [k for k, f in facts.items() if f["source"] == "database"]
            checks = [k for k in probes if facts[k]["kind"] == "health"]
            if (not checks or not valid(checks[-1])
                    or not connected(rows[int(checks[-1][1:])-1]["data"])
                    or any(facts[k].get("data", {}).get("reachable") is False for k in probes)):
                return "Required dependency database is unreachable or connectivity is unknown"
    return None


def review(result: Diagnosis, facts: dict, rows: list[dict], now: datetime,
           *, routes: set[str] | None = None) -> dict:
    """Only this decision may reach the approval gate."""
    action, target = result.proposed_action, result.target_service
    cited = set(result.evidence_for + result.evidence_against)
    usable = {k for k, f in facts.items() if not f.get("unavailable")}
    if not cited <= usable:
        raise ValueError("Unknown evidence citation")
    supporting = set(result.evidence_for)
    scoped = {k: f for k, f in facts.items() if f["target"] == target}
    reason = image = None
    if action == "escalate":
        reason = result.reasoning_summary
    elif not target:
        reason = "Missing target service"
    elif action == "rollback":
        reason, image = rollback(scoped, rows, supporting, now)
    elif action == "restart":
        states = [k for k, f in scoped.items() if f["source"] == "docker" and f["kind"] == "status"]
        reason = "No cited current stopped or unhealthy state for the target service"
        if states:
            key = states[-1]
            state = facts[key].get("data", {})
            stamp = utc(rows[int(key[1:]) - 1].get("observed_at"))
            stopped = state.get("container_state") in ("exited", "dead")
            unhealthy = state.get("container_state") == "running" and state.get("health") == "unhealthy"
            if not stamp or not now - STATE_AGE <= stamp <= now:
                reason = "Missing or stale target state timestamp"
            elif key in supporting and not facts[key].get("truncated") and (stopped or unhealthy):
                reason = dependency_failure(target, routes or set(), facts, rows, now)
    return {"action": "escalate" if reason else action, "reason": reason,
            "target": target if not reason else None, "rollback_image": image,
            "important_ids": [k for k, fact in facts.items() if fact.get("important")],
            "observations": observations(facts)}
