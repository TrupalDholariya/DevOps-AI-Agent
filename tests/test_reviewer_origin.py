"""Regression for Chrome's native form submission under no-referrer."""
import logging
import secrets

from fastapi.testclient import TestClient
from pydantic import SecretStr

from agent.api.reviewer import HOST, ORIGIN, create_app
from agent.core.config import Settings


def test_chrome_login_origin_and_private_logs(caplog):
    password = secrets.token_urlsafe(32)
    app = create_app(Settings(db_user="agent_reviewer"), SecretStr(password), "test-reviewer")
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as client:
        assert client.get("/login").headers["referrer-policy"] == "same-origin"
        form = {"credential": password}
        # Actual failing Chrome request had no Referer.
        headers = {"Host": HOST, "Origin": "null"}
        denied = client.post("/login", headers=headers, data=form)
        assert denied.status_code == 403 and denied.json()["detail"] == "Invalid review origin"
        assert "Origin='null' Referer=None Host='127.0.0.1:8002'" in caplog.text
        same = {"Host": HOST, "Origin": ORIGIN, "Referer": ORIGIN + "/login"}
        for origin in (None, "null", "https://example.invalid"):
            invalid = dict(same)
            if origin is None:
                del invalid["Origin"]
            else:
                invalid["Origin"] = origin
            assert client.post("/login", headers=invalid, data=form).status_code == 403
        assert client.post("/login", headers=same | {"Host": "localhost:8002"}, data=form).status_code == 400
        response = client.post("/login", headers=same, data=form)
        assert response.status_code == 303 and response.headers["location"] == "/"
        assert password not in caplog.text
        assert response.cookies["agent_review_session"] not in caplog.text
