"""Real PostgreSQL, separate reviewer/worker connections and process restarts."""
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from secrets import token_hex
from threading import Barrier
from time import monotonic, sleep
from typing import Iterator

import pytest
from fastapi.testclient import TestClient
from psycopg.errors import InsufficientPrivilege
from pydantic import SecretStr

from agent.core.config import Settings
from agent.api.reviewer import ORIGIN, create_app
from agent.db.session import database
from agent.schemas.alertmanager import Notification
from agent.services.alert_intake import store
from agent.worker.db import connect
from agent.worker.main import run_once
from agent.worker.queue import DB, LostClaim, claim, heartbeat, locked
from agent.workflow import graph
from agent.workflow.review import decide as submit_decision
from agent.evidence import client as mcp
from agent.evidence.client import invoke as real_invoke


async def offline_state(source: str, args: dict) -> dict:
    if source == "docker" and args["kind"] == "status":
        return {"status": "ok", "data": {"status": "exited", "id": "sha256:" + "b"*64,
                "container_id": "c"*64, "started_at": "2025-01-01T00:00:00Z"}}
    return {"status": "failed"}


@pytest.fixture
def recovered_payment(monkeypatch):
    """Positive, post-resolution observations for the existing payment lifecycle cases."""
    from agent.workflow import recovery

    async def read(source, args):
        if source == "docker":
            return {"status": "ok", "data": {"status": "running", "health": "healthy"}}
        metric = args["metric"]
        values = {"availability": ("", "1"), "traffic": ("/checkout", "9"),
                  "error_rate": ("/checkout", "0")}
        route, value = values[metric]
        return {"status": "ok", "data": {metric: [{"route": route, "value": value}]}}

    monkeypatch.setattr(recovery, "invoke", read)


def role(name: str) -> Settings:
    return Settings(db_user="agent_" + name,
                    db_password=SecretStr(os.environ[name.upper() + "_PASSWORD"]))


def deliver(key: str, status: str = "firing", alert: str = "payment_HighErrorRate") -> None:
    path = Path(f"monitoring/tests/fixtures/alertmanager/{alert}_{status}.json")
    body = json.loads(path.read_text())
    body["alerts"][0]["fingerprint"] = key
    engine = database(Settings())
    try:
        store(engine, Notification.model_validate_json(json.dumps(body)))
    finally:
        engine.dispose()


@pytest.fixture
def case(monkeypatch, request) -> Iterator[tuple[DB, DB, int, str]]:
    monkeypatch.setenv("MCP_ENABLED", "1")
    monkeypatch.setattr(mcp, "invoke", offline_state)
    s = Settings()
    assert (s.db_host, s.db_name, s.db_user) == ("test-db", "agent_test", "intake")
    with connect(role("worker")) as db, connect(role("reviewer")) as review:
        # Intake regression tests leave resolved pending investigations.
        while run_once(role("worker"), "drain"):
            pass
        key = token_hex(8)
        alert = getattr(request, "param", "payment_HighErrorRate")
        deliver(key, alert=alert)
        incident = db.execute("SELECT incident_id FROM alerts WHERE fingerprint=%s",
                              (key,)).fetchone()["incident_id"]
        yield db, review, incident, key
        for row in db.execute("SELECT fingerprint FROM alerts WHERE status='firing'").fetchall():
            if row["fingerprint"] == key:
                deliver(key, "resolved", alert)
            else:
                deliver(row["fingerprint"], "resolved")


def job(db: DB, incident: int) -> dict:
    return db.execute("SELECT * FROM jobs WHERE incident_id=%s", (incident,)).fetchone()


def proposal_id(db: DB, incident: int) -> str:
    return db.execute("SELECT review_proposal_id(j) AS id FROM jobs j WHERE incident_id=%s",
                      (incident,)).fetchone()["id"]


def decide(db: DB, incident: int, revision: int, decision: str) -> bool:
    return submit_decision(db, incident, revision, decision,
                           proposal_id=proposal_id(db, incident), actor="test-reviewer", source="cli")


def audit_events(incident: int, event: str) -> list[dict]:
    settings = Settings(db_user="postgres", db_password=SecretStr(os.environ["TEST_OBSERVER_PASSWORD"]))
    with connect(settings) as observer:
        return observer.execute("""
            SELECT details FROM audit_events WHERE incident_id=%s AND event_type=%s ORDER BY id
        """, (incident, event)).fetchall()


def web_reviewer() -> TestClient:
    return TestClient(create_app(role("reviewer"), SecretStr("test-web-credential"), "test-operator"),
                      base_url=ORIGIN, follow_redirects=False)


def login_reviewer(http: TestClient, incident: int, decision: str = "approve") -> dict:
    response = http.post("/login", data={"credential": "test-web-credential"}, headers={"Origin": ORIGIN})
    assert response.status_code == 303
    assert "HttpOnly" in response.headers["set-cookie"] and "SameSite=strict" in response.headers["set-cookie"]
    reviews = http.get("/api/proposals").json()
    item = next(row for row in reviews["proposals"] if row["incident_id"] == incident)
    return {key: item[key] for key in ("incident_id", "revision", "proposal_id")} | {
        "csrf": reviews["csrf"], "decision": decision,
    }


def test_review_api_requires_authentication_and_csrf(case):
    db, _, incident, _ = case
    assert run_once(role("worker"), "publish")
    with web_reviewer() as http:
        assert http.get("/api/proposals").status_code == 401
        assert http.get("/").headers["location"] == "/login"
        assert http.post("/api/decisions", json={}, headers={"Origin": ORIGIN}).status_code == 401
        request = login_reviewer(http, incident)
        assert http.post("/decision", data=request, headers={"Origin": "http://example.invalid"}).status_code == 403
        assert http.post("/api/decisions", json=request).status_code == 403
        assert http.post("/decision", data=request | {"csrf": "x" * 43},
                         headers={"Origin": ORIGIN}).status_code == 403
    assert job(db, incident)["status"] == "waiting_approval"
    assert not audit_events(incident, "approval_decided")
    assert not audit_events(incident, "simulated_execution")


def test_page_escapes_evidence_and_reject_is_terminal(case, monkeypatch):
    db, _, incident, _ = case
    line = "process exited <script>alert(1)</script>"

    async def read(source, args):
        if source == "docker" and args["kind"] == "logs":
            return {"status": "ok", "data": {"lines": [line]}}
        return await offline_state(source, args)

    monkeypatch.setattr(mcp, "invoke", read)
    assert run_once(role("worker"), "publish")
    with web_reviewer() as http:
        request = login_reviewer(http, incident, "reject")
        response = http.get("/")
        assert response.status_code == 200
        assert "<script>" not in response.text
        assert "process exited &lt;script&gt;alert(1)&lt;/script&gt;" in response.text
        assert http.post("/decision", data=request, headers={"Origin": ORIGIN}).status_code == 303
        assert http.post("/api/decisions", json=request | {"decision": "approve"},
                         headers={"Origin": ORIGIN}).status_code == 409
    assert run_once(role("worker"), "rejected")
    assert job(db, incident)["status"] == "escalated"
    assert db.execute("SELECT status FROM incidents WHERE id=%s", (incident,)).fetchone()["status"] == "open"
    details = audit_events(incident, "approval_decided")[0]["details"]
    assert (details["actor"], details["source"], details["decision"]) == ("test-operator", "page", "reject")
    assert datetime.fromisoformat(details["decided_at"]).tzinfo
    assert not audit_events(incident, "simulated_execution")


def test_concurrent_api_approval_is_recorded_and_consumed_once(case):
    db, _, incident, _ = case
    assert run_once(role("worker"), "publish")
    barrier = Barrier(2, timeout=10)

    def approve() -> int:
        with web_reviewer() as http:
            request = login_reviewer(http, incident)
            barrier.wait()
            return http.post("/api/decisions", json=request, headers={"Origin": ORIGIN}).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _: approve(), range(2))) == [201, 409]
    assert run_once(role("worker"), "consume")
    assert not run_once(role("worker"), "idle")
    assert job(db, incident)["outcome"] == "simulated_success"
    row = db.execute("SELECT created_at,consumed_at FROM approvals WHERE incident_id=%s",
                     (incident,)).fetchone()
    assert row["consumed_at"] >= row["created_at"]
    decisions = audit_events(incident, "approval_decided")
    assert len(decisions) == 1 and decisions[0]["details"]["source"] == "api"
    assert len(audit_events(incident, "simulated_execution")) == 1


@pytest.mark.parametrize("during_recheck", [False, True])
def test_expired_proposal_escalates_without_execution(case, monkeypatch, during_recheck):
    db, _, incident, _ = case
    assert run_once(role("worker"), "publish")

    def expire():
        db.execute("UPDATE jobs SET proposal_expires_at=clock_timestamp() WHERE incident_id=%s", (incident,))

    with web_reviewer() as http:
        request = login_reviewer(http, incident)
        if during_recheck:
            assert http.post("/api/decisions", json=request, headers={"Origin": ORIGIN}).status_code == 201

            async def expire_during_read(source, args):
                expire()
                return await offline_state(source, args)

            monkeypatch.setattr(mcp, "invoke", expire_during_read)
        else:
            expire()
            assert http.post("/api/decisions", json=request, headers={"Origin": ORIGIN}).status_code == 409
    assert run_once(role("worker"), "expired")
    row = job(db, incident)
    assert (row["status"], row["outcome"], row["executed_version"]) == ("escalated", "approval_expired", None)
    assert db.execute("SELECT status FROM incidents WHERE id=%s", (incident,)).fetchone()["status"] == "open"
    assert not audit_events(incident, "simulated_execution")


def test_changed_proposal_rejects_stale_browser_and_cli_id(case):
    db, review, incident, _ = case
    assert run_once(role("worker"), "publish")
    with web_reviewer() as http:
        request = login_reviewer(http, incident)
        db.execute("""
            UPDATE jobs SET proposal_display=jsonb_set(proposal_display, '{risk}', '"Changed risk"')
            WHERE incident_id=%s
        """, (incident,))
        assert http.post("/api/decisions", json=request, headers={"Origin": ORIGIN}).status_code == 409
        assert not submit_decision(review, incident, request["revision"], "approve",
                                   proposal_id=request["proposal_id"], actor="test-reviewer", source="cli")
    assert not audit_events(incident, "simulated_execution")


@pytest.mark.parametrize("case", ["database_DatabaseConnectionFailure"], indirect=True)
def test_stopped_database_approval_is_simulation_only(case, monkeypatch):
    db, reviewer, incident, _ = case
    assert os.environ["MODEL_PROVIDER"] == "fake"
    samples = []
    live = os.getenv("TEST_STOPPED_SHOPKART_DB") == "1"

    async def read(source, args):
        if source != "docker" or args != {"service": "database", "kind": "status"}:
            return {"status": "failed"}
        result = await (real_invoke if live else offline_state)(source, args)
        assert result["data"]["status"] == "exited"
        samples.append(result["data"])
        return result

    monkeypatch.setattr(mcp, "invoke", read)
    assert run_once(role("worker"), "database-proposal")
    row = job(db, incident)
    assert row["status"] == "waiting_approval" and row["executed_version"] is None
    assert row["proposal_action"] == "simulate_restart"
    assessment = row["diagnosis_review"]
    assert assessment["target"] == "database" and assessment["action"] == "restart"
    assert len(samples) == 1 and assessment["expected"]["container_id"] == samples[0]["container_id"]
    assert decide(reviewer, incident, 1, "approve")
    assert run_once(role("worker"), "database-resume")
    row = job(db, incident)
    assert (row["executed_version"], row["outcome"]) == (1, "simulated_success")
    assert len(samples) == 2 and samples[0] == samples[1]
    if live:
        import asyncio
        after = asyncio.run(real_invoke("docker", {"service": "database", "kind": "status"}))
        assert after["data"] == samples[0]


def ten_minutes_later(monkeypatch):
    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(minutes=10)

    monkeypatch.setattr(graph, "datetime", Later)
    monkeypatch.setattr(mcp, "datetime", Later)


def test_ten_minute_approval_refreshes_unchanged_failure(case, monkeypatch):
    db, reviewer, i, _ = case
    calls = []

    async def read(source, args):
        calls.append((source, args))
        return await offline_state(source, args)

    monkeypatch.setattr(mcp, "invoke", read)
    assert run_once(role("worker"), "publish")
    calls.clear()

    ten_minutes_later(monkeypatch)
    assert decide(reviewer, i, 1, "approve")
    assert run_once(role("worker"), "resume")
    row = job(db, i)
    assert (row["executed_version"], row["outcome"]) == (1, "simulated_success")
    assert ("docker", {"service": "payment", "kind": "status"}) in calls


@pytest.mark.parametrize("change", [
    {"status": "running", "health": "unhealthy"},
    {"container_id": "d"*64},
    {"id": "sha256:" + "e"*64},
    {"started_at": "2025-01-02T00:00:00Z"},
])
def test_live_change_needs_another_approval(case, monkeypatch, change):
    db, reviewer, i, _ = case
    assert run_once(role("worker"), "publish")

    async def changed(source, args):
        result = await offline_state(source, args)
        if "data" in result:
            result["data"].update(change)
        return result

    monkeypatch.setattr(mcp, "invoke", changed)
    assert decide(reviewer, i, 1, "approve")
    assert run_once(role("worker"), "recheck")
    row = job(db, i)
    assert row["status"] == "waiting_approval" and row["executed_version"] is None
    assert row["revision"] == row["proposal_version"] == 2
    assert not decide(reviewer, i, 1, "approve")
    assert decide(reviewer, i, 2, "approve")
    assert run_once(role("worker"), "second-approval")
    assert job(db, i)["executed_version"] == 2


def test_reassessment_cannot_transfer_approval_between_services(case, monkeypatch):
    db, reviewer, i, _ = case
    assert run_once(role("worker"), "publish")
    assert job(db, i)["diagnosis_review"]["target"] == "payment"
    assert decide(reviewer, i, 1, "approve")

    async def changed(source, args):
        result = await offline_state(source, args)
        if source == "database":
            return {"status": "ok", "data": {"health": [True, "on"]}}
        if "data" in result and args["service"] in ("payment", "database"):
            result["data"].update(status="running", health="healthy")
        return result

    monkeypatch.setattr(mcp, "invoke", changed)
    monkeypatch.setattr(mcp, "plan", lambda _: [
        ("docker", {"service": target, "kind": "status"}) for target in ("api", "payment", "database")]
        + [("database", {"check": "health"})])
    assert run_once(role("worker"), "reassess")
    revised = job(db, i)
    assert revised["diagnosis_review"]["target"] == "api"
    assert revised["status"] == "waiting_approval" and revised["executed_version"] is None
    assert decide(reviewer, i, 2, "approve")
    assert run_once(role("worker"), "resume")
    assert job(db, i)["executed_version"] == 2


@pytest.mark.parametrize("outcome", ["unavailable", "healthy", "resolved"])
@pytest.mark.usefixtures("recovered_payment")
def test_live_check_cannot_execute_on_failed_read_or_recovery(case, monkeypatch, outcome):
    db, reviewer, i, key = case
    assert run_once(role("worker"), "publish")
    assert decide(reviewer, i, 1, "approve")

    async def recheck(source, args):
        if outcome == "unavailable":
            return {"status": "failed"}
        result = await offline_state(source, args)
        if "data" in result:
            if outcome == "resolved":
                deliver(key, "resolved")
            else:
                result["data"].update(status="running", health="healthy")
        return result

    monkeypatch.setattr(mcp, "invoke", recheck)
    assert run_once(role("worker"), "recheck")
    row = job(db, i)
    assert row["executed_version"] is None
    assert row["outcome"] == {"healthy": "diagnosis_escalated", "resolved": "self_resolved",
                              "unavailable": "live_check_unavailable"}[outcome]


@pytest.mark.parametrize("live_rate", [1, 0, None])
def test_diagnosis_rollback_requires_exact_approval(case: tuple, monkeypatch, live_rate) -> None:
    db, review, i, _ = case
    fake = graph.Fake
    now = datetime.now(timezone.utc)
    collect = mcp.collect
    reads = []

    async def live(source, args):
        reads.append(source)
        if source == "metrics" and args["metric"] == "error_rate":
            if live_rate is None:
                return {"status": "failed"}
            return {"status": "ok", "data": {"error_rate": [{"route": "/x", "value": live_rate}]}}
        result = await offline_state(source, args)
        if "data" in result:
            result["data"].update(status="running", started_at=(now - timedelta(seconds=40)).isoformat())
        return result

    async def samples(db, owner, revision, service):
        rows = []
        for age, image, rate in [(65, "a", 0), (35, "b", 1)]:
            for source, args, data, offset in [
                ("docker", {"kind": "image"}, {"image": image, "id": "sha256:" + image * 64,
                 "running": True, "started_at": (now - timedelta(seconds=age+5)).isoformat()}, 0),
                ("metrics", {"metric": "error_rate"}, {"error_rate": [{"route": "/x", "value": rate}]},
                 -1 if rate == 0 else 31),
            ]:
                rows.append(dict(source=source, arguments=dict(service=service, **args), data=data,
                                 status="ok", revision=revision,
                                 observed_at=(now - timedelta(seconds=age-offset)).isoformat()))
        status = await live("docker", {"service": service, "kind": "status"})
        rows.append(dict(source="docker", arguments={"service": service, "kind": "status"},
                         revision=revision, observed_at=now.isoformat(), **status))
        return rows

    monkeypatch.setattr(mcp, "collect", samples)
    response = graph.Diagnosis(status="diagnosed", root_cause="Release regression",
                               evidence_for=["E1", "E2", "E3", "E4"], target_service="payment",
                               evidence_against=[], proposed_action="rollback",
                               reasoning_summary="Offline simulation")
    monkeypatch.setattr(graph, "Fake", lambda *_: fake(graph.Reply(response.model_dump_json())))
    assert run_once(role("worker"), "rollback")
    row = job(db, i)
    assert row["proposal_action"] == "simulate_rollback" and row["executed_version"] is None
    assert row["diagnosis_review"]["rollback_image"] == "sha256:" + "a"*64
    assert not decide(review, i, 2, "approve")
    reads.clear()
    # A new revision has different evidence IDs. Use its own offline response.
    monkeypatch.setattr(graph, "Fake", fake)
    monkeypatch.setattr(mcp, "collect", collect)
    monkeypatch.setattr(mcp, "invoke", live)
    ten_minutes_later(monkeypatch)
    assert decide(review, i, 1, "approve")
    assert run_once(role("worker"), "rollback")
    assert reads[:2] == ["metrics", "docker"]
    if live_rate == 1:
        assert reads == ["metrics", "docker"]
        assert job(db, i)["outcome"] == "simulated_success"
    else:
        row = job(db, i)
        assert row["executed_version"] is None and row["status"] == "escalated"
        if live_rate == 0:
            assert row["revision"] == 2 and row["outcome"] == "diagnosis_escalated"
        else:
            assert row["outcome"] == "live_check_unavailable"


def test_invalid_diagnosis_never_reaches_approval(case: tuple, monkeypatch) -> None:
    db, review, i, _ = case
    fake = graph.Fake(graph.Reply("{}"), graph.Reply("{}"))
    monkeypatch.setattr(graph, "Fake", lambda *_: fake)
    assert run_once(role("worker"), "invalid")
    row = job(db, i)
    assert row["status"] == "escalated" and row["executed_version"] is None
    assert row["diagnosis_review"]["reason"] == "invalid_output"
    assert row["diagnosis_review"]["observations"]["E1"]["important"]
    assert not decide(review, i, 1, "approve")


@pytest.mark.parametrize("action", ["restart", "rollback"])
def test_unsupported_recommendation_is_visible_but_not_approvable(case, monkeypatch, action):
    db, reviewer, i, _ = case

    async def invoke(source, args):
        if source == "docker" and args["kind"] == "status":
            return {"status": "ok", "data": {"status": "running", "health": "healthy"}}
        if source == "metrics" and args["metric"] == "memory":
            return {"status": "ok", "data": {"memory": [{"route": "", "value": "0.9"}]}}
        return {"status": "failed"}

    monkeypatch.setattr(mcp, "invoke", invoke)
    response = graph.Diagnosis(status="diagnosed", root_cause="Simulated assertion",
                               evidence_for=["E1"], evidence_against=[], proposed_action=action,
                               target_service="payment", reasoning_summary="Offline simulation")
    fake = graph.Fake(graph.Reply(response.model_dump_json()))
    monkeypatch.setattr(graph, "Fake", lambda *_: fake)
    assert run_once(role("worker"), "policy")
    row = job(reviewer, i)
    decision = row["diagnosis_review"]
    assert row["status"] == "escalated" and row["proposal_version"] is None
    assert decision["action"] == "escalate" and decision["model"]["proposed_action"] == action
    assert any(f.get("data", {}).get("percent_of_container_limit") == 90
               for f in decision["observations"].values())
    assert not decide(reviewer, i, 1, "approve")
    assert job(db, i)["executed_version"] is None


def test_changed_target_cannot_use_approval(case):
    db, reviewer, i, _ = case
    assert run_once(role("worker"), "publish")
    assert job(reviewer, i)["diagnosis_review"]["target"] == "payment"
    assert decide(reviewer, i, 1, "approve")
    db.execute("""UPDATE jobs SET diagnosis_review=jsonb_set(diagnosis_review,'{target}','"api"')
                  WHERE incident_id=%s""", (i,))
    assert run_once(role("worker"), "resume")
    row = job(db, i)
    assert row["outcome"] == "invalid_approval" and row["executed_version"] is None


def test_intake_cannot_read_diagnosis_review(case):
    with connect(Settings()) as intake, pytest.raises(InsufficientPrivilege):
        intake.execute("SELECT diagnosis_review FROM jobs LIMIT 1")


def test_model_refresh_calls_mcp_and_checkpoints_new_citation(case: tuple, monkeypatch) -> None:
    from langgraph.checkpoint.postgres import PostgresSaver
    from agent.evidence import client

    db, _, incident, _ = case
    calls = []
    request = ("docker", {"service": "api", "kind": "status"})

    async def invoke(source: str, args: dict) -> dict:
        calls.append((source, args))
        result = await offline_state(source, args)
        if source == "database":
            return {"status": "ok", "data": {"health": [True, "on"]}}
        if args.get("service") in ("database", "payment"):
            return {"status": "ok", "data": {"status": "running", "health": "healthy"}}
        result["data"]["status"] = "running" if len(calls) == 1 else "exited"
        return result

    response = graph.Diagnosis(status="diagnosed", root_cause="Process exited",
                               target_service="api",
                               evidence_for=["E5"], evidence_against=["E1"],
                               proposed_action="restart", reasoning_summary="New status")
    fake = graph.Fake(graph.Reply('{"refresh":["E1"]}'), graph.Reply(response.model_dump_json()))
    monkeypatch.setattr(graph, "Fake", lambda *_: fake)
    monkeypatch.setenv("MCP_ENABLED", "1")
    db_state = ("docker", {"service": "database", "kind": "status"})
    db_health = ("database", {"check": "health"})
    payment = ("docker", {"service": "payment", "kind": "status"})
    monkeypatch.setattr(client, "plan", lambda _: [request, db_state, payment, db_health])
    monkeypatch.setattr(client, "invoke", invoke)
    assert run_once(role("worker"), "refresh")
    assert calls == [request, db_health, db_state, payment, request]
    assert "exited" in fake.requests[1][1]
    config = {"configurable": {"thread_id": f"incident-{incident}"}}
    state = PostgresSaver(db).get(config)["channel_values"]
    assert state["diagnosis"]["evidence_for"] == ["E5"]
    assert state["evidence"][0]["data"]["status"] == "running"
    assert state["evidence"][4]["arguments"] == request[1]
    assert state["evidence"][4]["data"]["status"] == "exited"
    assert job(db, incident)["status"] == "waiting_approval"


def test_planted_secrets_absent_from_checkpoints_and_audit(case: tuple, monkeypatch) -> None:
    from langgraph.checkpoint.postgres import PostgresSaver
    from agent.evidence import client

    db, review, incident, _ = case
    planted = [token_hex(12) for _ in range(5)]

    async def reply(source: str, args: dict) -> dict:
        if source == "database":
            raise ValueError("password=" + planted[0])
        if source == "github":
            return {"status": "ok", "data": [{"sha": planted[1], "message": "token=" + planted[2]}]}
        return {"status": "ok", "data": {"status": "exited", "id": "sha256:" + "b"*64,
                                          "container_id": "c"*64, "started_at": "2025-01-01T00:00:00Z",
                                          "logs": "sample line\nAuthorization: Bearer " + planted[3],
                                          "nested": [{"password": planted[4]}]}}

    monkeypatch.setenv("MCP_ENABLED", "1")
    monkeypatch.setattr(client, "invoke", reply)
    assert run_once(role("worker"), "redaction")
    assert job(db, incident)["status"] == "waiting_approval"
    config = {"configurable": {"thread_id": f"incident-{incident}"}}
    snapshots = [row.checkpoint["channel_values"] for row in PostgresSaver(db).list(config)]
    # Only the isolated test database owner may inspect the append-only audit table.
    with connect(Settings(db_user="postgres", db_password=SecretStr(os.environ["TEST_OBSERVER_PASSWORD"]))) as observer:
        events = observer.execute("SELECT event_type,details FROM audit_events WHERE incident_id=%s",
                                  (incident,)).fetchall()
    assert any(s.get("evidence") for s in snapshots)
    assert "sample line" in str(snapshots) and "[REDACTED]" in str(snapshots)
    for kind in ("evidence_started", "evidence_finished"):
        assert sum(e["event_type"] == kind for e in events) == len(client.plan("payment"))
    assert all(secret not in str(snapshots) and secret not in str(events) for secret in planted)


def process(name: str, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, AGENT_DB_USER="agent_" + name,
               AGENT_DB_PASSWORD=os.environ[name.upper() + "_PASSWORD"])
    if name == "worker" and args[:2] == ("-m", "agent.worker.main"):
        # Child processes do not inherit pytest's mocked MCP transport.
        bootstrap = ("from integration_tests.test_workflow import mcp, offline_state; "
                     "mcp.invoke = offline_state; from agent.worker.main import main; main()")
        args = ("-c", bootstrap, *args[2:])
    return subprocess.run([sys.executable, *args], env=env, timeout=40)


def test_restart_and_offline_approval(case: tuple) -> None:
    db, review, i, key = case
    for _ in range(2):
        process("worker", "-m", "agent.worker.main", "--once").check_returncode()
        assert job(db, i)["status"] == "waiting_approval"
    deliver(key)  # duplicate should preserve the pending approval
    process("reviewer", "-m", "agent.cli", "approve", str(i), "--revision", "1",
            "--proposal-id", proposal_id(review, i), "--actor", "offline-reviewer").check_returncode()
    assert not decide(review, i, 1, "reject")
    assert job(db, i)["executed_version"] is None
    process("worker", "-m", "agent.worker.main", "--once").check_returncode()
    row = job(db, i)
    assert (row["outcome"], row["executed_version"], row["attempts"]) == ("simulated_success", 1, 0)
    details = audit_events(i, "approval_decided")[0]["details"]
    assert details["actor"] == "offline-reviewer" and details["source"] == "cli"
    assert datetime.fromisoformat(details["decided_at"]).tzinfo
    assert not run_once(role("worker"), "idle")


def test_two_workers_and_expired_claim(case: tuple) -> None:
    db, _, i, _key = case
    barrier = Barrier(2, timeout=10)

    def race(name: str):
        with connect(role("worker")) as conn:
            barrier.wait()
            return claim(conn, name, role("worker"))

    with ThreadPoolExecutor(2) as pool:
        winners = [c for c in pool.map(race, ["one", "two"]) if c]
    assert len(winners) == 1 and winners[0].incident == i
    db.execute("UPDATE jobs SET lease_until=now() WHERE incident_id=%s", (i,))
    assert run_once(role("worker"), "replacement")
    assert job(db, i)["attempts"] == 1
    with pytest.raises(LostClaim), locked(db, winners[0]):
        pytest.fail("old worker retained ownership")


@pytest.mark.parametrize("phase", ["before", "investigation", "waiting", "approved", "execution"])
@pytest.mark.usefixtures("recovered_payment")
def test_recovery(case: tuple, phase: str, monkeypatch: pytest.MonkeyPatch) -> None:
    db, review, i, key = case
    worker = role("worker")
    if phase == "before":
        deliver(key, "resolved")
    if phase in {"investigation", "execution"}:
        @contextmanager
        def resolve_between_nodes(*args):
            with locked(*args) as current:
                yield current
            if current["steps"] == (1 if phase == "investigation" else 4):
                deliver(key, "resolved")
        monkeypatch.setattr(graph, "locked", resolve_between_nodes)
    assert run_once(worker, "first")
    if phase in {"waiting", "approved", "execution"}:
        if phase != "waiting":
            assert decide(review, i, 1, "approve")
        if phase != "execution":
            deliver(key, "resolved")
        assert run_once(worker, "second")
    row = job(db, i)
    assert row["outcome"] == "self_resolved" and row["executed_version"] is None
    assert row["steps"] >= 5


def test_changed_evidence(case: tuple) -> None:
    db, review, i, key = case
    worker = role("worker")
    assert run_once(worker, "first") and decide(review, i, 1, "approve")
    deliver(token_hex(8))
    assert run_once(worker, "second")
    assert job(db, i)["proposal_version"] == 2
    assert not decide(review, i, 1, "approve")
    deliver(key, "resolved")
    assert run_once(worker, "third")
    row = job(db, i)
    assert row["proposal_version"] == 3 and row["executed_version"] is None
    assert decide(review, i, 3, "reject")
    assert run_once(worker, "last")
    assert job(db, i)["status"] == "escalated"


def test_crash_after_execution_commit(case: tuple) -> None:
    db, review, i, _ = case
    assert run_once(role("worker"), "first") and decide(review, i, 1, "approve")
    # Kill the process after the effect commits, before LangGraph saves its result.
    crash = """
import os
from contextlib import contextmanager
from agent.workflow import graph
from agent.worker.queue import locked
from agent.worker.main import main
from integration_tests.test_workflow import mcp, offline_state
mcp.invoke = offline_state
@contextmanager
def stop(*args):
    with locked(*args) as row:
        yield row
    if row['steps'] == 5:
        os._exit(77)
graph.locked = stop
main()
"""
    assert process("worker", "-c", crash, "--once").returncode == 77
    assert job(db, i)["executed_version"] == 1
    db.execute("UPDATE jobs SET lease_until=now() WHERE incident_id=%s", (i,))
    assert run_once(role("worker"), "replacement")
    assert job(db, i)["outcome"] == "simulated_success"
    assert db.execute("SELECT count(*) AS n FROM workflow.checkpoints WHERE thread_id=%s",
                      (f"incident-{i}",)).fetchone()["n"] > 5


def test_verification_failure(case: tuple) -> None:
    db, review, i, _ = case
    assert run_once(role("worker"), "first") and decide(review, i, 1, "approve")
    assert run_once(role("worker"), "second", verify_success=False)
    assert job(db, i)["status"] == "escalated"
    assert not run_once(role("worker"), "third")


@pytest.mark.parametrize("setting", ["step_limit", "total_steps"])
def test_limits(case: tuple, setting: str) -> None:
    db, _, i, _ = case
    assert run_once(role("worker").model_copy(update={setting: 2}), "limited")
    assert job(db, i)["outcome"] == "step_limit"


def test_permissions(case: tuple) -> None:
    db, review, i, _ = case
    assert run_once(role("worker"), "first")
    with pytest.raises(InsufficientPrivilege):
        decide(db, i, 1, "approve")
    with pytest.raises(InsufficientPrivilege):
        review.execute("UPDATE jobs SET status='completed' WHERE incident_id=%s", (i,))
    with connect(Settings()) as intake, pytest.raises(InsufficientPrivilege):
        decide(intake, i, 1, "approve")


def test_heartbeat_and_recovery_limit(case: tuple) -> None:
    db, _, i, _ = case
    worker = role("worker").model_copy(update={"heartbeat_seconds": 0.1, "max_recoveries": 0})
    with connect(worker) as session:
        owner = claim(session, "original", worker)
        assert owner.incident == i
        initial = job(db, i)["lease_until"]
        with heartbeat(worker, owner):
            end = monotonic() + 4
            while monotonic() < end and job(db, i)["lease_until"] == initial:
                sleep(0.05)
            assert job(db, i)["lease_until"] > initial
        db.execute("UPDATE jobs SET lease_until=now() WHERE incident_id=%s", (i,))
        assert not run_once(worker, "blocked_by_saver")
    assert run_once(worker, "replacement")
    assert job(db, i)["outcome"] == "recovery_limit"


def test_late_alert_after_simulated_success(case: tuple) -> None:
    db, review, i, _ = case
    worker = role("worker")
    assert run_once(worker, "first") and decide(review, i, 1, "approve")
    assert run_once(worker, "execute")
    deliver(token_hex(8))
    assert run_once(worker, "revisit")
    row = job(db, i)
    assert row["outcome"] == "changed_after_execution" and row["executed_version"] == 1
    assert not run_once(worker, "idle")


def test_crash_between_interrupt_and_queue_update(case: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent.worker import main

    db, review, i, _ = case
    worker = role("worker")
    with monkeypatch.context() as patch:
        def crash(*args: object) -> None:
            raise RuntimeError("simulated interruption")
        patch.setattr(main, "release", crash)
        with pytest.raises(RuntimeError, match="simulated interruption"):
            run_once(worker, "first")
    assert job(db, i)["status"] == "running"
    assert run_once(worker, "replacement")
    assert job(db, i)["steps"] == 4
    assert decide(review, i, 1, "approve")
    assert run_once(worker, "resume")
    assert job(db, i)["outcome"] == "simulated_success"



@pytest.mark.usefixtures("recovered_payment")
def test_old_approval_cannot_target_recurrence(case: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    db, review, i, key = case
    worker = role("worker")
    assert run_once(worker, "publish") and decide(review, i, 1, "approve")
    other = token_hex(8)

    @contextmanager
    def replace_before_execution(*args):
        with locked(*args) as row:
            yield row
        if row["steps"] == 4:  # approval read, execute has not started
            deliver(key, "resolved")
            deliver(other)

    monkeypatch.setattr(graph, "locked", replace_before_execution)
    assert run_once(worker, "resume")
    newer = db.execute("SELECT id FROM incidents WHERE service='payment' AND status='open'").fetchone()
    assert newer["id"] != i
    assert job(db, i)["outcome"] == "self_resolved"
    assert job(db, i)["executed_version"] is None
    assert run_once(worker, "next")
    assert job(db, newer["id"])["status"] == "waiting_approval"
    assert job(db, newer["id"])["executed_version"] is None


@pytest.mark.parametrize("event", ["approve", "reject", "resolved"])
@pytest.mark.usefixtures("recovered_payment")
def test_event_between_interrupt_and_wait(case: tuple, event: str,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    from agent.worker import main

    db, review, i, key = case
    real_release = main.release

    def concurrent_event(conn, owner, outcome, version=None):
        if outcome is None:
            assert job(db, i)["status"] == "running"
            if event == "resolved":
                deliver(key, "resolved")
            else:
                assert decide(review, i, version, event)
        real_release(conn, owner, outcome, version)

    monkeypatch.setattr(main, "release", concurrent_event)
    assert run_once(role("worker"), "publish")
    assert job(db, i)["status"] == "waiting_approval"
    assert run_once(role("worker"), "resume")
    result = job(db, i)
    assert result["outcome"] == {"approve": "simulated_success", "reject": "rejected_or_missing",
                                 "resolved": "self_resolved"}[event]
    assert result["executed_version"] == (1 if event == "approve" else None)


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_exact_proposal_revision(case: tuple, decision: str) -> None:
    db, review, i, _ = case
    worker = role("worker")
    assert run_once(worker, "first")
    deliver(token_hex(8))
    assert not decide(review, i, 2, decision)  # evidence changed, proposal still v1
    assert run_once(worker, "refresh")
    args = ("-m", "agent.cli", decision, str(i))
    proposal = proposal_id(review, i)
    assert process("reviewer", *args).returncode == 2
    for wrong in (1, 3):
        assert process("reviewer", *args, "--revision", str(wrong), "--proposal-id", proposal).returncode == 2
        assert not review.execute(
            "INSERT INTO approvals(incident_id,revision,decision,proposal_id,actor,source) "
            "VALUES (%s,%s,%s,%s,'test-reviewer','cli')", (i, wrong, decision, proposal)).rowcount
    assert job(db, i)["status"] == "waiting_approval"
    process("reviewer", *args, "--revision", "2", "--proposal-id", proposal).check_returncode()
    assert run_once(worker, "accepted")
    assert job(db, i)["executed_version"] == (2 if decision == "approve" else None)


def test_leases_use_database_time(case: tuple) -> None:
    db, _, i, _ = case
    worker = role("worker").model_copy(update={"heartbeat_seconds": 0.1})
    with connect(worker) as session, session.transaction():
        # PostgreSQL now() stays fixed at transaction start, unlike the host clock.
        start = session.execute("SELECT now() AS ts").fetchone()["ts"]
        session.execute("SELECT pg_sleep(0.05)")
        owner = claim(session, "clock", worker)
        row = job(session, i)
        assert row["heartbeat_at"] == start
        assert (row["lease_until"] - start).total_seconds() == worker.lease_seconds
    with heartbeat(worker, owner):
        deadline = monotonic() + 4
        while monotonic() < deadline and job(db, i)["heartbeat_at"] == start:
            sleep(0.05)
        current = db.execute("""
            SELECT heartbeat_at > %s AND heartbeat_at <= clock_timestamp()
              AND lease_until = heartbeat_at + make_interval(secs=>%s) AS valid
            FROM jobs WHERE incident_id=%s
        """, (start, worker.lease_seconds, i)).fetchone()
        assert current["valid"]


def test_worker_role(case: tuple) -> None:
    db, _, i, _ = case
    identity = db.execute("""
        SELECT current_user AS name, rolsuper, rolcreaterole, rolcreatedb,
               has_table_privilege(current_user,'approvals','INSERT') AS can_approve,
               has_table_privilege(current_user,'alerts','UPDATE') AS can_change_alert
        FROM pg_roles WHERE rolname=current_user
    """).fetchone()
    assert identity == dict(name="agent_worker", rolsuper=False, rolcreaterole=False,
                            rolcreatedb=False, can_approve=False, can_change_alert=False)
    with pytest.raises(ValueError, match="agent_worker"):
        run_once(Settings(db_user="postgres"), "wrong-role")
    assert run_once(role("worker"), "restricted")
    assert job(db, i)["status"] == "waiting_approval"


def test_webhook_never_runs_graph(case: tuple, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient
    from langgraph.graph.state import CompiledStateGraph
    from agent.main import app

    db, _, i, key = case
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(True)
        pytest.fail("Webhook attempted to invoke or resume LangGraph")

    def post(client, status, fingerprint):
        path = Path(f"monitoring/tests/fixtures/alertmanager/payment_HighErrorRate_{status}.json")
        body = json.loads(path.read_text())
        body["alerts"][0]["fingerprint"] = fingerprint
        assert client.post("/webhooks/alertmanager", json=body).status_code == 200

    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer " + app.state.token.decode()
        with monkeypatch.context() as patch:
            for method in ("invoke", "ainvoke", "stream", "astream"):
                patch.setattr(CompiledStateGraph, method, forbidden)
            post(client, "resolved", key)
            other = token_hex(8)
            post(client, "firing", other)
            assert job(db, i)["steps"] == 0
        worker = role("worker")
        assert run_once(worker, "resolved") and run_once(worker, "pause")
        new = db.execute("SELECT incident_id FROM alerts WHERE fingerprint=%s",
                         (other,)).fetchone()["incident_id"]
        paused = job(db, new)
        assert paused["status"] == "waiting_approval"
        for method in ("invoke", "ainvoke", "stream", "astream"):
            monkeypatch.setattr(CompiledStateGraph, method, forbidden)
        post(client, "resolved", other)
        after = job(db, new)
        assert after["revision"] > paused["revision"]
        assert after["status"] == "waiting_approval" and after["steps"] == paused["steps"]
        assert not calls


@pytest.mark.parametrize("case", ["database_DatabaseConnectionFailure"], indirect=True)
@pytest.mark.parametrize("scenario", [
    "success", "before", "after", "timeout", "failed", "healthy", "version", "changed",
    "expired", "tampered", "disabled", "used", "missing",
])
def test_executor_restart(case, monkeypatch, scenario):
    from agent.executor import main, unlock

    db, reviewer, incident, _ = case
    monkeypatch.setenv("EXECUTOR_ENABLED", "true")
    assert run_once(role("worker"), "publish")
    row = job(db, incident)
    assert row["proposal_action"] == "real_restart"
    before = row["diagnosis_review"]["expected"]
    assert before["service"] == "database"
    with pytest.raises(InsufficientPrivilege):
        db.execute("UPDATE approvals SET consumed_at=now()")
    with pytest.raises(InsufficientPrivilege):
        decide(db, incident, 1, "approve")
    assert decide(reviewer, incident, 1, "approve")
    assert run_once(role("worker"), "handoff")
    assert job(db, incident)["status"] == "awaiting_executor"
    live = before.copy()
    calls = []
    if scenario == "healthy":
        live.update(status="running", health="healthy")
    if scenario == "version":
        live["image_id"] = "sha256:" + "f"*64
    if scenario == "changed":
        live["restarts"] = 4
    if scenario == "expired":
        db.execute("UPDATE jobs SET proposal_expires_at=now() WHERE incident_id=%s", (incident,))
    if scenario == "tampered":
        db.execute("UPDATE jobs SET proposal_display='{}' WHERE incident_id=%s", (incident,))

    def dispatch(state):
        if scenario == "before":
            raise SystemExit
        calls.append(state)
        if scenario == "timeout":
            raise TimeoutError
        live.update(status="running", health="healthy", started_at="2026-01-01T00:00:00Z")
        if scenario == "after":
            raise SystemExit

    monkeypatch.setattr(main, "inspect", lambda _: live.copy())
    monkeypatch.setattr(main, "dispatch", dispatch)
    monkeypatch.setattr(main, "verify", lambda *_: {"verified": scenario != "failed"})
    with connect(role("executor")) as executor:
        if scenario == "used":
            executor.execute("UPDATE approvals SET consumed_at=now() WHERE incident_id=%s", (incident,))
        if scenario == "missing":
            admin = Settings(db_user="postgres", db_password=SecretStr(os.environ["TEST_OBSERVER_PASSWORD"]))
            with connect(admin) as observer:
                observer.execute("UPDATE approvals SET proposal_id=NULL WHERE incident_id=%s", (incident,))
        if scenario == "disabled":
            monkeypatch.delenv("EXECUTOR_ENABLED")
            assert not main.run_once(executor)
            assert not calls
            monkeypatch.setenv("EXECUTOR_ENABLED", "true")
        if scenario in ("before", "after"):
            with pytest.raises(SystemExit):
                main.run_once(executor)
        assert main.run_once(executor)
        assert not main.run_once(executor)
        if scenario in ("before", "timeout"):
            assert audit_events(incident, "execution_unclear")
            assert executor.execute("SELECT phase FROM execution.runs WHERE incident_id=%s",
                                    (incident,)).fetchone()["phase"] == "unclear"
            if scenario == "timeout":
                alert = "database_DatabaseConnectionFailure"
                deliver(case[3], "resolved", alert)
                key = token_hex(8)
                deliver(key, alert=alert)
                other = db.execute("SELECT incident_id FROM alerts WHERE fingerprint=%s",
                                   (key,)).fetchone()["incident_id"]
                assert run_once(role("worker"), "second")
                assert decide(reviewer, other, 1, "approve")
                assert run_once(role("worker"), "second")
                assert main.run_once(executor)
                assert job(db, other)["outcome"] == "service_locked"
                deliver(key, "resolved", alert)
            monkeypatch.setattr(unlock, "inspect", lambda _: live.copy())
            monkeypatch.setattr("builtins.input", lambda _: f"RELEASE {incident}")
            with connect(role("unlock")) as operator:
                unlock.release(operator, incident, "test-human")
            assert audit_events(incident, "execution_released")[0]["details"]["actor"] == "test-human"
            assert not main.run_once(executor)
    assert len(calls) == int(scenario in ("success", "after", "failed", "timeout", "disabled"))
    assert len(audit_events(incident, "execution_intent")) == int(bool(calls) or scenario == "before")
    expected = "completed" if scenario in ("success", "after", "disabled") else "escalated"
    assert job(db, incident)["status"] == expected
    assert not audit_events(incident, "simulated_execution")


def test_real_rollback_escalates(case, monkeypatch):
    db, reviewer, incident, _ = case
    monkeypatch.setenv("EXECUTOR_ENABLED", "true")
    response = graph.Diagnosis(status="diagnosed", root_cause="Simulated release",
                               evidence_for=["E1"], evidence_against=[], proposed_action="rollback",
                               target_service="payment", reasoning_summary="Offline simulation")
    fake = graph.Fake(graph.Reply(response.model_dump_json()))
    monkeypatch.setattr(graph, "Fake", lambda *_: fake)
    assert run_once(role("worker"), "rollback")
    row = job(db, incident)
    assert row["status"] == "escalated"
    assert "deployment history" in row["diagnosis_review"]["reason"]
    assert row["proposal_version"] is None
    assert audit_events(incident, "rollback_deferred")


@pytest.mark.parametrize("case", ["database_DatabaseConnectionFailure"], indirect=True)
@pytest.mark.parametrize("signal", ["healthy", "missing", "unreachable", "down", "stopped", "timeout",
                                    "after_handoff", "missing_after_handoff"])
def test_database_resolution_requires_positive_evidence(case, monkeypatch, signal):
    from agent.workflow import recovery

    db, reviewer, incident, key = case
    monkeypatch.setenv("EXECUTOR_ENABLED", "true")
    assert run_once(role("worker"), "publish")
    assert decide(reviewer, incident, 1, "approve")
    if signal.endswith("handoff"):
        assert run_once(role("worker"), "handoff")
        assert job(db, incident)["status"] == "awaiting_executor"
    deliver(key, "resolved", "database_DatabaseConnectionFailure")

    async def read(source, args):
        if source == "docker":
            data = {"status": "exited" if signal == "stopped" else "running", "health": "healthy"}
        elif source == "database":
            data = {"reachable": False} if signal == "unreachable" else {"health": [True, "on"]}
        else:
            metric = args["metric"]
            if signal == "timeout":
                raise TimeoutError
            value = "0" if signal == "down" and metric == "availability" else "1"
            data = {metric: [] if signal.startswith("missing") and metric == "database_up"
                    else [{"route": "", "value": value}]}
        return {"status": "ok", "data": data}

    monkeypatch.setattr(recovery, "invoke", read)
    assert run_once(role("worker"), "resolution")
    row = job(db, incident)
    assert row["executed_version"] is None
    assert (row["status"], row["outcome"]) == (
        ("completed", "self_resolved") if signal in ("healthy", "after_handoff") else ("escalated", "resolution_unconfirmed"))
    assert not audit_events(incident, "execution_intent")


@pytest.mark.parametrize("case", ["database_DatabaseConnectionFailure"], indirect=True)
def test_replay_143_144_database_first_then_api_symptoms(case, monkeypatch):
    db, reviewer, database_id, _ = case
    monkeypatch.setenv("EXECUTOR_ENABLED", "true")

    async def read(source, args):
        if source == "database":
            return {"status": "ok", "data": {"reachable": False}}
        reply = await offline_state(source, args)
        if source == "docker" and args["kind"] == "status" and args["service"] == "api":
            reply["data"].update(status="running", health="unhealthy", container_id="a"*64)
        return reply

    monkeypatch.setattr(mcp, "invoke", read)
    assert run_once(role("worker"), "database")
    assert job(db, database_id)["diagnosis_review"]["target"] == "database"
    keys = []
    for fixture in ("latency_HighLatency", "bad-release_HighErrorRate"):
        key = token_hex(8)
        keys.append((key, fixture))
        path = Path(f"monitoring/tests/fixtures/alertmanager/{fixture}_firing.json")
        body = json.loads(path.read_text())
        body["alerts"][0].update(fingerprint=key)
        body["alerts"][0]["labels"]["route"] = "/products"
        engine = database(Settings())
        try:
            store(engine, Notification.model_validate_json(json.dumps(body)))
        finally:
            engine.dispose()
    assert run_once(role("worker"), "api")
    api = db.execute("SELECT incident_id FROM alerts WHERE fingerprint=%s", (key,)).fetchone()["incident_id"]
    row = job(db, api)
    assert row["revision"] == 2 and row["status"] == "escalated"
    assert row["diagnosis_review"]["model"]["target_service"] == "api"
    assert "database" in row["diagnosis_review"]["reason"]
    assert row["proposal_version"] is None and not decide(reviewer, api, 2, "approve")
    assert not audit_events(api, "execution_intent")
    assert decide(reviewer, database_id, 1, "approve")
    assert run_once(role("worker"), "handoff")
    assert job(db, database_id)["status"] == "awaiting_executor"
    from agent.executor import main
    expected = job(db, database_id)["diagnosis_review"]["expected"]
    calls = []
    monkeypatch.setattr(main, "inspect", lambda _: expected if not calls else dict(
        expected, started_at="2026-12-30T09:00:15Z", status="running", health="healthy"))
    monkeypatch.setattr(main, "dispatch", lambda before: calls.append(before["service"]))
    monkeypatch.setattr(main, "verify", lambda *_: {"verified": True})
    with connect(role("executor")) as executor:
        assert main.run_once(executor)
    assert calls == ["database"] and job(db, database_id)["outcome"] == "verified"
    for key, fixture in keys:
        deliver(key, "resolved", fixture)


def test_audit_trigger_keeps_all_timestamp_digits(case):
    _, _, incident, _ = case
    settings = Settings(db_user="postgres", db_password=SecretStr(os.environ["TEST_OBSERVER_PASSWORD"]))
    with connect(settings) as observer, observer.transaction(force_rollback=True):
        observer.execute("CREATE TEMP TABLE test_decisions AS SELECT * FROM approvals WITH NO DATA")
        observer.execute("""CREATE TRIGGER audit_test AFTER INSERT ON test_decisions
                            FOR EACH ROW EXECUTE FUNCTION public.audit_approval()""")
        for revision, micros in enumerate((0, 100000, 120000, 123000, 123400, 123450, 123456), 1):
            stamp = datetime(2026, 12, 30, 8, 38, 8, micros, tzinfo=timezone.utc)
            observer.execute("""INSERT INTO test_decisions(incident_id, revision, created_at, source)
                                VALUES (%s,%s,%s,%s)""", (incident, revision, stamp, ("page", "cli", "api")[revision%3]))
            value = observer.execute("""SELECT details->>'decided_at' AS stamp FROM audit_events
                WHERE incident_id=%s AND event_type='approval_decided' ORDER BY id DESC LIMIT 1""",
                                     (incident,)).fetchone()["stamp"]
            assert value == stamp.isoformat(timespec="microseconds")
            assert datetime.fromisoformat(value) == stamp


@pytest.mark.parametrize("case", ["latency_HighLatency"], indirect=True)
@pytest.mark.parametrize("failure", ["stopped", "unknown", "unreachable", "reserved", "changed"])
def test_executor_blocks_dependency_loss_after_approval(case, monkeypatch, failure):
    from agent.executor import main
    db, reviewer, incident, _ = case
    monkeypatch.setenv("EXECUTOR_ENABLED", "true")

    async def read(source, args):
        if source == "database":
            return {"status": "ok", "data": {"health": [True, "on"]}} if args["check"] == "health" else {
                "status": "failed"}
        reply = await offline_state(source, args)
        if "data" in reply and args["service"] == "database":
            reply["data"].update(status="running", health="healthy")
        return reply

    monkeypatch.setattr(mcp, "invoke", read)
    assert run_once(role("worker"), "publish")
    assert decide(reviewer, incident, 1, "approve")
    assert run_once(role("worker"), "handoff")
    expected = job(db, incident)["diagnosis_review"]["expected"]
    assert expected["service"] == "api"
    checks = []

    def inspect(name):
        if name == "api":
            return expected
        checks.append(name)
        if failure == "unknown":
            raise TimeoutError()
        status = "exited" if failure == "stopped" else "running"
        return dict(expected, service=name, status=status, health="healthy", started_at=str(len(checks)))

    async def connectivity():
        return failure != "unreachable"

    monkeypatch.setattr(main, "inspect", inspect)
    monkeypatch.setattr(main, "database_available", connectivity)
    monkeypatch.setattr(main, "dispatch", lambda _: pytest.fail("Unsafe restart"))
    with connect(role("executor")) as executor:
        if failure == "reserved":
            # A different service owns the database throughout verification.
            key = token_hex(8)
            deliver(key, alert="database_DatabaseConnectionFailure")
            existing = executor.execute("SELECT incident_id AS id FROM alerts WHERE fingerprint=%s",
                                        (key,)).fetchone()
            with executor.transaction(force_rollback=True):
                executor.execute("""INSERT INTO execution.runs
                    (incident_id, revision, proposal_id, service, before_state, phase)
                    VALUES (%s,1,'reserved','database','{}','verifying')""", (existing["id"],))
                assert main.prepare(executor, incident) is None
                assert executor.execute("SELECT outcome FROM jobs WHERE incident_id=%s",
                                        (incident,)).fetchone()["outcome"] == "service_locked"
            deliver(key, "resolved", "database_DatabaseConnectionFailure")
            monkeypatch.setattr(main, "database_available", unavailable_database)
        assert main.run_once(executor)
    assert job(db, incident)["status"] == "escalated"
    if failure == "changed":
        assert job(db, incident)["outcome"] == "dependency_changed"
    assert not audit_events(incident, "execution_intent")
    assert db.execute("SELECT consumed_at FROM approvals WHERE incident_id=%s",
                      (incident,)).fetchone()["consumed_at"] is None


async def unavailable_database():
    return False
