import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from monitoring.receiver.main import app

client = TestClient(app)


def test_log_only(capsys: pytest.CaptureFixture) -> None:
    payload = {"alerts": [{"annotations": {"summary": "sample\nline"}}]}
    assert client.post("/webhooks/alertmanager", json=payload).status_code == 204
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 and json.loads(lines[0]) == payload
    assert client.post("/webhooks/alertmanager", json=[]).status_code == 422


def test_captured_pairs() -> None:
    root = Path(__file__).parent / "fixtures/alertmanager"
    pairs = list(root.glob("*_firing.json"))
    assert len(pairs) >= 9
    for path in pairs:
        firing = json.loads(path.read_text())
        resolved = json.loads(path.with_name(path.name.replace("_firing", "_resolved")).read_text())
        assert firing["status"] == "firing" and resolved["status"] == "resolved"
        for field in ("labels", "fingerprint", "startsAt"):
            assert firing["alerts"][0][field] == resolved["alerts"][0][field]
