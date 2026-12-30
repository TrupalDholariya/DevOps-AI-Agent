import asyncio
import json
from pathlib import Path
from secrets import token_hex
import time

import pytest
from pydantic import SecretStr

from scripts import evaluate_suite as suite
from agent.diagnosis.provider import Fake, Options, Reply
from agent.diagnosis.service import fallback

STAMP = "2026-01-02T12:00:00+00:00"


def checkpoint(_):
    rows = [dict(source="metrics", arguments={"service": "api", "metric": "memory"},
                 status="ok", revision=1, data={"memory": [{"route": "", "value": ".89"}]},
                 expected="hidden-label", test_name="test_private")]
    return 1, rows, STAMP, STAMP


def test_only_originals_without_directory_access(monkeypatch):
    def forbidden(*args):
        pytest.fail("Original run attempted folder discovery")
    monkeypatch.setattr(Path, "glob", forbidden)
    assert suite.cases("original") == tuple(range(133, 141))


def test_repeat_resume_and_frozen_inputs(tmp_path, monkeypatch):
    monkeypatch.setattr(suite, "capture", checkpoint)
    monkeypatch.setattr(suite, "ORIGINAL", (133,))
    ok = Reply(fallback("Insufficient data").model_dump_json())
    fake = Fake(ok, Reply(finish="rate_limit", retry_after=300), ok, Reply(finish="truncated"))
    monkeypatch.setattr(suite, "Groq", lambda *_: fake)
    secret = token_hex()
    options = Options(groq_api_key=SecretStr(secret))

    def run():
        asyncio.run(suite.run("original", True, tmp_path, options, "frozen"))

    with pytest.raises(suite.Pause):
        run()
    folder = tmp_path / "frozen" / "original"
    first = (folder / "133-1.json").read_bytes()
    assert not (folder / "133-2.json").exists()
    run()
    run()
    assert (folder / "133-1.json").read_bytes() == first
    assert len(fake.requests) == 4
    for n in range(1, 4):
        raw = (folder / f"133-{n}.json").read_text()
        assert secret not in raw
        report = json.loads(raw)
        assert report["technical_failure"] == ("truncated" if n == 3 else None)
        assert report["identity"]["repetition"] == n
        assert report["decision"]["important_ids"] == ["E1"]
        message = report["messages"][0]
        assert (message["system"], message["user"], message["cap"]) == fake.requests[0]
        assert all(x not in message["user"] for x in ("133", "test_private", "hidden-label"))
    monkeypatch.setattr(suite, "SYSTEM", "changed")
    with pytest.raises(SystemExit, match="Refusing"):
        run()


def test_quota_reserve_pacing_and_retry():
    quota = suite.Quota({"x-ratelimit-remaining-requests": "2", "x-ratelimit-reset-requests": "30m"},
                        time.time())
    with pytest.raises(suite.Pause, match="reserve"):
        suite.wait_seconds(quota, 2)
    quota.headers.update({"x-ratelimit-remaining-requests": "40", "x-ratelimit-remaining-tokens": "100",
                          "x-ratelimit-reset-tokens": "10s", "retry-after": "18"})
    assert 17 <= suite.wait_seconds(quota, 2) <= 18
    quota.headers.clear()
    assert 6 <= suite.wait_seconds(quota, 2) <= 6.5


def test_policy_and_invented_ids(tmp_path):
    def trial(ids):
        response = Reply(json.dumps(dict(status="diagnosed", root_cause="Excess memory",
            proposed_action="restart", target_service="api", evidence_for=ids, evidence_against=[],
            reasoning_summary="Memory usage is high.")))
        return asyncio.run(suite.trial(Fake(response, response), suite.Quota(), tmp_path,
                                       2, Options(), checkpoint(133), {}))

    blocked = trial(["E1"])
    assert blocked["diagnosis"]["proposed_action"] == "restart"
    assert blocked["decision"]["action"] == "escalate"
    assert trial(["E99"])["technical_failure"] == "unknown_citation"
