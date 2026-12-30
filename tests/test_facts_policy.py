import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from agent.diagnosis.action_policy import review
from agent.diagnosis.facts import ERROR, LATENCY, MEMORY, RESTARTS, normalize
from agent.diagnosis.provider import Fake, Options, Reply
from agent.diagnosis.service import Diagnosis, fallback, investigate

NOW = datetime(2025, 8, 1, 12, tzinfo=timezone.utc)


def row(kind, data, target="api", age=0, **changes):
    metric = kind in ("memory", "restarts", "error_rate", "latency")
    if metric:
        args = {"service": target, "metric": kind}
        data = {kind: [{"route": "" if kind in ("memory", "restarts") else "/x", "value": data}]}
    else:
        args = {"service": target, "kind": kind}
    entry = dict(source="metrics" if metric else "docker", arguments=args, revision=7,
                 observed_at=(NOW - timedelta(seconds=age)).isoformat(), data=data, status="ok")
    return {**entry, **changes}


def proposal(action="restart", ids=("E1",), target="api"):
    return Diagnosis(status="diagnosed", root_cause="Reported condition", evidence_for=list(ids),
                     evidence_against=[], proposed_action=action, target_service=target,
                     reasoning_summary="Review the observations")


def assess(rows, result=None):
    return review(result or proposal(), normalize(rows, 7), rows, NOW)


def healthy_database():
    return [row("status", {"status": "running", "health": "healthy"}, "database"),
            dict(source="database", arguments={"check": "health"}, revision=7,
                 observed_at=NOW.isoformat(), status="ok", data={"health": [True, "on"]})]


def test_thresholds_track_monitoring():
    config = Path("monitoring/prometheus/alerts.yml").read_text()
    assert f"shopkart_memory_ratio > {MEMORY}" in config
    assert f"changes(shopkart_start_seconds[2m]) >= {RESTARTS}" in config
    assert f"[30s])) > {ERROR}" in config
    assert f"[30s]))) > {LATENCY:g}" in config


def test_distinct_counters_thresholds_and_percentage():
    facts = normalize([row("status", {"status": "running", "restarts": 0}),
                       row("memory", "0.8886260986328125"), row("restarts", "3"),
                       row("memory", 0.8), row("restarts", 2), row("memory", "NaN")], 7)
    assert facts["E1"]["data"]["docker_restart_count"] == 0
    assert facts["E2"]["data"]["percent_of_container_limit"] == 88.86
    assert facts["E3"]["data"]["max_process_start_changes"] == 3
    assert facts["E3"]["data"]["window_seconds"] == 120
    assert [k for k, fact in facts.items() if fact.get("important")] == ["E2", "E3"]
    assert facts["E6"]["unavailable"] and "data" not in facts["E6"]


@pytest.mark.parametrize(("stamp", "expected"), [
    ("2025-08-01T11:59:59Z", "before_incident"), ("2025-08-01T14:00:00+02:00", "during_incident"),
    ("2025-08-01T12:00:05+00:00", "during_incident"), ("2025-08-01T12:00:06Z", "after_incident"),
    ("2025-08-01T12:00:05", "unknown"), ("invalid", "unknown"), (None, "unknown")])
def test_log_timeline(stamp, expected):
    line = json.dumps({"timestamp": stamp, "error": "no response"})
    raw = "2025-08-01 11:54:04.534 UTC [42] ERROR: denied\n" + line
    facts = normalize([row("logs", {"logs": raw}, truncated=True)], 7, NOW.isoformat(),
                      (NOW + timedelta(seconds=5)).isoformat())
    first, second = facts["E1"]["data"]
    assert first["timing"] == "before_incident" and first["seconds_from_start"] == -355.466
    assert second["timing"] == expected and facts["E1"]["truncated"]


@pytest.mark.parametrize("state", [{"status": "exited"}, {"status": "dead"},
                                   {"status": "running", "health": "unhealthy"}])
def test_restart_supported_by_direct_state(state):
    assert assess([row("status", state), *healthy_database()])["action"] == "restart"


@pytest.mark.parametrize("samples", [
    [row("status", {"status": "running", "health": "healthy"})],
    [row("status", {"status": "exited"}, "database")],
    [row("status", {"status": "exited"}, age=121)],
    [row("status", {"status": "exited"}, truncated=True)],
    [row("status", {"status": "exited"}), row("status", {"status": "running"})],
    [row("status", {"status": "exited"}), row("status", {}, status="failed")],
    [row("status", {"status": "exited"}, observed_at=None)],
    [row("memory", .99)], [row("restarts", 9)], [row("error_rate", 1)], [row("latency", 5)],
    [row("logs", {"logs": "ERROR: status exited"})],
])
def test_no_unsupported_restart(samples):
    decision = assess([*samples, *healthy_database()])
    assert decision["action"] == "escalate" and decision["reason"] and decision["target"] is None


def deployment():
    return [row("error_rate", 0, age=90),
            row("image", {"image": "v1", "id": "sha256:" + "a"*64, "running": True,
                          "started_at": "2025-08-01T09:00:00Z"}, age=85),
            row("image", {"image": "v2", "id": "sha256:" + "b"*64, "running": True,
                          "started_at": "2025-08-01T11:59:00.123456789Z"}, age=45),
            row("error_rate", 1)]


def test_rollback_requires_cited_version_and_matching_errors():
    samples = deployment()
    result = proposal("rollback", ("E1", "E2", "E3", "E4"))
    decision = assess(samples, result)
    assert decision["action"] == "rollback" and decision["rollback_image"] == samples[1]["data"]["id"]
    assert "previous" in assess(samples[2:], proposal("rollback", ("E1", "E2")))["reason"]
    for omitted in result.evidence_for:
        ids = [key for key in result.evidence_for if key != omitted]
        assert assess(samples, proposal("rollback", ids))["action"] == "escalate"


def test_post_deployment_collection_and_refresh_cannot_prove_previous_image():
    from agent.evidence.client import plan
    from agent.workflow.preflight import bind_proposal

    calls = plan("api")
    assert calls.count(("docker", {"service": "api", "kind": "image"})) == 1
    assert calls.count(("metrics", {"service": "api", "metric": "error_rate"})) == 1
    before_rate, before_image, current, errors = deployment()
    status = row("status", {"status": "running", "container_id": "c"*64,
                            "id": current["data"]["id"], "started_at": current["data"]["started_at"]})
    after = [current, errors, status]
    assert "previous" in assess(after, proposal("rollback", ("E1", "E2")))["reason"]
    refreshed = after + [current, errors]
    assert assess(refreshed, proposal("rollback", ("E1", "E2", "E4", "E5")))["action"] == "escalate"
    only_image = [before_image, *after]
    assert assess(only_image, proposal("rollback", ("E1", "E2", "E3")))["action"] == "escalate"
    with_baseline = [before_rate, before_image, *after]
    decision = assess(with_baseline, proposal("rollback", ("E1", "E2", "E3", "E4")))
    bind_proposal(decision, with_baseline, 7, NOW)
    assert decision["action"] == "rollback"
    assert decision["rollback_image"] == before_image["data"]["id"]


@pytest.mark.parametrize("change", [
    lambda r: r[1]["data"].pop("id"),
    lambda r: r[1]["data"].pop("running"),
    lambda r: r[2]["data"].update(started_at="2025-08-01T10:00:00Z"),
    lambda r: r[2]["data"].update(running=False),
    lambda r: r[1]["data"].update(id=r[2]["data"]["id"]),
    lambda r: r[1].update(observed_at=(NOW - timedelta(hours=1)).isoformat()),
    lambda r: r[2]["arguments"].update(service="payment"),
    lambda r: r[2].update(truncated=True),
    lambda r: r[3]["arguments"].update(service="payment"),
    lambda r: r[3]["data"]["error_rate"][0].update(route="/other"),
    lambda r: r[0]["data"]["error_rate"][0].update(value=1),
    lambda r: r[3].update(observed_at=(NOW - timedelta(seconds=60)).isoformat()),
    lambda r: r[3].update(observed_at=(NOW - timedelta(seconds=25)).isoformat()),
])
def test_unsupported_rollback(change):
    samples = deployment()
    change(samples)
    assert assess(samples, proposal("rollback", ("E1", "E2", "E3", "E4")))["action"] == "escalate"


@pytest.mark.parametrize("reply", [
    Reply(fallback("uncertain").model_dump_json()), Reply("{}"), Reply(finish="truncated"),
    Reply(finish="rate_limit", retry_after=500), Reply(finish="unavailable", retry_after=500),
    Reply(proposal(ids=["E99"]).model_dump_json()), Reply(proposal().model_dump_json()),
])
def test_important_observations_survive_escalation(reply):
    rows = [row("memory", .91), row("restarts", 5), row("status", {}, status="timeout")]
    facts = normalize(rows, 7)
    result = asyncio.run(investigate(Fake(reply, reply), facts, Options(), lambda _: None))
    final = assess(rows, result)
    assert final["action"] == "escalate"
    assert final["observations"]["E1"]["important"] and final["observations"]["E2"]["important"]
    assert final["observations"]["E3"]["unavailable"]
    assert "E99" not in str(final)


def test_missing_evidence_and_wrong_revision():
    assert assess([], fallback("timeout"))["observations"]["collection"]["unavailable"]
    with pytest.raises(ValueError, match="Unknown evidence"):
        assess([row("status", {"status": "exited"}, revision=6)])


@pytest.mark.parametrize("failure", ["missing", "stopped", "stale", "truncated", "unknown",
                                     "unreachable", "contradiction", "missing_probe"])
def test_dependency_must_be_confirmed(failure):
    docker, probe = healthy_database()
    rows = [row("status", {"status": "running", "health": "unhealthy"}), docker, probe]
    if failure == "missing":
        rows.pop(1)
    elif failure == "stopped":
        docker["data"]["status"] = "exited"
    elif failure == "stale":
        docker["observed_at"] = (NOW - timedelta(seconds=121)).isoformat()
    elif failure == "truncated":
        probe["truncated"] = True
    elif failure == "unknown":
        docker["status"] = "timeout"
    elif failure == "unreachable":
        probe["data"] = {"reachable": False}
    elif failure == "contradiction":
        rows.append(dict(probe, arguments={"check": "connections"}, data={"reachable": False}))
    else:
        rows.pop()
    assert assess(rows)["action"] == "escalate"
    assert "database" in assess(rows)["reason"]


def test_dependency_graph_is_bounded_and_fails_closed(monkeypatch):
    from agent.dependencies import REQUIRED, dependencies

    assert set(REQUIRED) == {"api", "database", "payment"}
    assert dependencies("api", {"/products"}) == ["database"]
    assert dependencies("api", {"/checkout"}) == ["database", "payment"]
    monkeypatch.setitem(REQUIRED, "database", ("payment",))
    assert dependencies("api", set()) == ["database", "payment"]
    monkeypatch.setitem(REQUIRED, "payment", ("api",))
    assert assess([row("status", {"status": "exited"}), *healthy_database()])["action"] == "escalate"
    with pytest.raises(ValueError):
        dependencies("other", set())
