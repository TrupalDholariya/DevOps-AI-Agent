from types import SimpleNamespace

from fastapi.testclient import TestClient
from pydantic import SecretStr

from agent.api import reviewer
from agent.core.config import Settings


def test_local_session_expires_and_cookie_contains_no_credential(monkeypatch):
    clock = SimpleNamespace(time=lambda: 1000)
    monkeypatch.setattr(reviewer, "time", clock)
    app = reviewer.create_app(Settings(db_user="agent_reviewer"), SecretStr("example-passphrase"), "operator")
    with TestClient(app, base_url=reviewer.ORIGIN, follow_redirects=False) as http:
        assert http.get("/login", headers={"Host": "other.test:8002"}).status_code == 400
        assert http.post("/login", data={"credential": "example-passphrase"}).status_code == 403
        assert http.post("/login", data={"credential": "wrong"},
                         headers={"Origin": reviewer.ORIGIN}).status_code == 401
        response = http.post("/login", data={"credential": "example-passphrase"},
                             headers={"Origin": reviewer.ORIGIN})
        assert response.status_code == 303
        cookie = response.headers["set-cookie"]
        assert "example-passphrase" not in cookie
        assert "HttpOnly" in cookie and "SameSite=strict" in cookie
        assert f"Max-Age={reviewer.SESSION_SECONDS}" in cookie
        assert response.headers["cache-control"] == "no-store"
        # An empty submission reaches validation only with an authenticated session.
        assert http.post("/api/decisions", json={}, headers={"Origin": reviewer.ORIGIN}).status_code == 400
        clock.time = lambda: 1000 + reviewer.SESSION_SECONDS
        assert http.get("/api/proposals").status_code == 401


def test_diagnosis_text_is_escaped():
    from datetime import datetime, timezone

    item = {
        "incident_id": 1, "revision": 1, "expires_at": datetime.now(timezone.utc),
        "action": "simulate_restart", "proposal_id": "a" * 64,
        "display": {"service": "database", "risk": "risk", "alerts": [], "evidence": []},
        "assessment": {
            "model": {"root_cause": "<img src=x onerror=alert(1)>",
                      "reasoning_summary": "A < B", "evidence_for": [], "evidence_against": []},
            "target": "database", "rollback_image": None,
            "expected": {"image_id": "b", "container_id": "c"},
            "observations": {}, "important_ids": [],
        },
    }
    html = reviewer.proposal(item, "csrf")
    assert "<img" not in html and "&lt;img src=x onerror=alert(1)&gt;" in html
    assert "A &lt; B" in html
