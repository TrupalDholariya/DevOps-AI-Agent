"""No real socket, ShopKart, or monitoring traffic."""
import httpx
import pytest
from fastapi.testclient import TestClient

from agent.executor import proxy, verify
from agent.executor.state import identity


def container() -> dict:
    return {"id": "sha256:" + "a"*64, "container_id": "b"*64, "status": "exited",
            "health": None, "started_at": "old"}


@pytest.mark.parametrize("path", ["database/create", "database/remove", "database/exec",
                                  "worker/start", "agent-db/restart", "api/stop", "api/rollback"])
def test_forbidden_proxy_path(monkeypatch, path):
    monkeypatch.setenv("EXECUTOR_ENABLED", "true")
    assert TestClient(proxy.app).post("/" + path, json={}).status_code == 422


@pytest.mark.parametrize("service", ["database", "api", "payment"])
@pytest.mark.parametrize("verb", ["start", "restart"])
def test_only_exact_operation(monkeypatch, service, verb):
    raw = container()
    if verb == "restart":
        raw.update(status="running", health="unhealthy")
    expected = identity(service, raw)
    calls = []

    async def inspect(*args):
        if args[0] != service:
            return dict(container(), status="running", health="healthy")
        return raw

    def engine(request):
        calls.append((request.method, request.url.path, request.content))
        return httpx.Response(204)

    monkeypatch.setattr(proxy, "inspect", inspect)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **kwargs: httpx.MockTransport(engine))
    monkeypatch.delenv("EXECUTOR_ENABLED", raising=False)
    client = TestClient(proxy.app)
    url = f"/{service}/{verb}"
    assert client.post(url, json=expected).status_code == 403
    monkeypatch.setenv("EXECUTOR_ENABLED", "true")
    assert client.post(url, json=dict(expected, image_id="other")).status_code == 409
    other = "start" if verb == "restart" else "restart"
    assert client.post(f"/{service}/{other}", json=expected).status_code == 409
    assert client.post(url, json=expected).status_code == 200
    assert calls == [("POST", "/containers/" + "b"*64 + "/" + verb, b"")]


@pytest.mark.parametrize("traffic", [0, 3, 10, None])
def test_read_only_verification(traffic):
    def handler(request):
        assert request.method == "GET"
        if request.url.path == "/health/ready":
            return httpx.Response(200, json={"status": "ready"})
        if request.url.path == "/products":
            return httpx.Response(200, json=[{"id": 1}])
        assert request.url.path == "/api/v1/query"
        value = traffic if "increase" in request.url.params["query"] else 1
        rows = [{"value": [0, str(value)]}] if value is not None else []
        return httpx.Response(200, json={"status": "success", "data": {"result": rows}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        if traffic is None:
            with pytest.raises(ValueError):
                verify.sample(client, "database", set())
        else:
            assert verify.sample(client, "database", set()) == (traffic == 10)
        assert not verify.sample(client, "api", {"/checkout"})


@pytest.mark.parametrize("fail", [False, True])
def test_sustained_window(monkeypatch, fail):
    clock = [0]
    state = identity("database", dict(container(), status="running", health="healthy"))
    monkeypatch.setattr(verify, "inspect", lambda _: state)
    monkeypatch.setattr(verify, "sample", lambda *_: not fail or clock[0] < 55)
    monkeypatch.setattr(verify.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(verify.time, "sleep", lambda n: clock.__setitem__(0, clock[0]+n))
    assert verify.verify(state, set())["verified"] is not fail
    assert clock[0] == (55 if fail else 60)


def test_proxy_blocks_api_if_database_drops_before_dispatch(monkeypatch):
    monkeypatch.setenv("EXECUTOR_ENABLED", "true")
    calls = []

    async def unavailable(name, kind):
        calls.append((name, kind))
        return container()

    monkeypatch.setattr(proxy, "inspect", unavailable)
    result = TestClient(proxy.app).post("/api/start", json=identity("api", container()))
    assert result.status_code == 409
    assert calls == [("database", "status")]
