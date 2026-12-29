import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from agent.evidence.common import clean, bounded
from agent.evidence.client import plan
from agent.evidence.proxy import app, unpack
from agent.evidence.server import create, queries


def test_status_binds_state_and_identifiers_from_one_inspect(monkeypatch):
    from agent.evidence import proxy
    from agent.evidence.common import scrub

    paths = []

    async def inspect(client, path):
        paths.append(path)
        return json.dumps({
            "Id": "a"*64, "Image": "sha256:" + "b"*64, "RestartCount": 1,
            "Config": {"Labels": {"com.docker.compose.project": "shopkart-local",
                                  "com.docker.compose.service": "api"}},
            "State": {"Status": "exited", "ExitCode": 1, "OOMKilled": False,
                      "StartedAt": "2025-01-01T00:00:00Z", "FinishedAt": "2025-01-01T00:00:05Z"}
        }).encode()

    monkeypatch.setattr(proxy, "read", inspect)
    data = scrub(asyncio.run(proxy.inspect("api", "status")))
    assert paths == ["/containers/shopkart-local-api-1/json"]
    assert data["status"] == "exited" and data["container_id"] == "a"*64
    assert data["id"] == "sha256:" + "b"*64 and data["finished_at"] == "2025-01-01T00:00:05Z"
    assert scrub({"container_id": "secret"})["container_id"] == "[REDACTED]"


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_proxy_denies_writes(method):
    client = TestClient(app)
    assert client.request(method, "/api/status").status_code == 405
    assert client.request(method, "/containers/api/restart").status_code == 404


def test_engine_restart_and_delete_never_reach_socket(monkeypatch):
    from agent.evidence import proxy

    async def forbidden(*args):
        pytest.fail("write reached the Docker transport")

    monkeypatch.setattr(proxy, "read", forbidden)
    client = TestClient(app)
    path = "/containers/shopkart-local-api-1"
    assert client.post(path + "/restart").status_code == 404
    assert client.delete(path + "?force=true").status_code == 405
    assert client.delete("/api/status").status_code == 405


def test_allowlist():
    assert TestClient(app).get("/worker/status").status_code == 422
    with pytest.raises(ValueError):
        plan("worker")
    with pytest.raises(ValueError):
        queries('api"} or up')


@pytest.mark.parametrize("name,args", [
    ("docker", {"service": "api", "kind": "restart"}),
    ("docker", {"service": "api", "kind": "delete"}),
    ("docker", {"service": "worker", "kind": "logs"}),
    ("database", {"check": "DELETE FROM orders"}),
    ("database", {"check": "health", "sql": "DELETE FROM orders"}),
    ("github", {"kind": "commits", "repository": "other/repo"}),
    ("metrics", {"metric": "up", "service": "api"}),
    ("github", {"kind": "push"}),
])
def test_mcp_refuses(name, args):
    from mcp.server.fastmcp.exceptions import ToolError
    server = create(name)
    with pytest.raises(ToolError):
        asyncio.run(server.call_tool(name, args))


@pytest.mark.parametrize("line", [
    "Authorization: Bearer privatevalue", "password=privatevalue",
    "postgresql://shop:privatevalue@db/shop", '{"api_key":"privatevalue"}',
    "-----BEGIN PRIVATE KEY-----\nprivatevalue\n-----END PRIVATE KEY-----",
    "ghp_privatevalue", "Set-Cookie: privatevalue",
])
def test_redaction(line):
    raw = line.encode()
    assert "privatevalue" not in clean(line)
    assert "privatevalue" not in unpack(b"\x01\0\0\0" + len(raw).to_bytes(4, "big") + raw)


def test_bounds_and_metrics():
    assert bounded("a"*20000)["truncated"]
    for service in ("api", "payment"):
        assert set(queries(service)) == {"memory", "latency", "error_rate", "restarts"}
        assert all(service + ":8000" in q for q in queries(service).values())


def test_github_fixed_paths_and_structured_results(monkeypatch):
    from agent.evidence import server
    from mcp.server.fastmcp.exceptions import ToolError

    monkeypatch.setenv("EVIDENCE_REPO", "owner/project")
    monkeypatch.delenv("EVIDENCE_TOKEN", raising=False)
    sha = "a" * 40
    paths = []

    async def fake_read(client, url, cap):
        paths.append(url)
        if url.endswith(sha):
            return json.dumps({"files": [{"filename": "app.py", "patch": "+secret=privatevalue"}]}).encode()
        return json.dumps([{"sha": sha, "commit": {"author": {"date": "2026-01-01"},
                           "message": "token=privatevalue"}}]).encode()

    monkeypatch.setattr(server, "read", fake_read)
    github = create("github")
    for args in [{"kind": "commits"}, {"kind": "diff", "sha": sha}]:
        content, structured = asyncio.run(github.call_tool("github", args))
        assert structured["data"] and not structured["truncated"]
        assert "privatevalue" not in str((content, structured))
    with pytest.raises(ToolError):
        asyncio.run(github.call_tool("github", {"kind": "diff", "sha": "../other"}))
    base = "https://api.github.com/repos/owner/project/commits"
    assert paths == [base + "?per_page=10", base + "/" + sha]


def test_partial_failure_and_audit(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from agent.evidence import client

    events = []
    monkeypatch.setattr(client, "locked", lambda *args: nullcontext())
    monkeypatch.setattr(client, "audit", lambda db, owner, event, **meta: events.append((event, meta)))

    async def fake_call(source, args):
        if source == "docker":
            raise asyncio.TimeoutError()
        if source == "database":
            raise ValueError("secret=privatevalue")
        return {"status": "ok", "data": {"sample": 1}}

    monkeypatch.setattr(client, "invoke", fake_call)
    owner = SimpleNamespace(incident=2)
    results = asyncio.run(client.collect(None, owner, 3, "api"))
    assert len(events) == 2 * len(results) == 2 * len(plan("api"))
    assert {r["status"] for r in results} == {"failed", "ok", "timeout"}
    assert "privatevalue" not in str((events, results))
    assert asyncio.run(client.collect(None, owner, 3, "unknown")) == []
    assert events[-1][0] == "evidence_rejected"
