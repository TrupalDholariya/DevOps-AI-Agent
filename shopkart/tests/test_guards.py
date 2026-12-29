"""Safety checks that require no running containers."""
import importlib
from pathlib import Path

import pytest
from fastapi import HTTPException

from scripts import controller


def test_memory_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DB_PASSWORD", "")
    monkeypatch.setenv("SHOPKART_LOCAL", "1")
    monkeypatch.setenv("RUNTIME_PROFILE", "2")
    api = importlib.import_module("app.main")
    monkeypatch.setattr(Path, "exists", lambda self: True)
    monkeypatch.setattr(Path, "read_text", lambda self: "max")
    monkeypatch.setattr(api, "bytearray", lambda _: pytest.fail("Unsafe allocation"), raising=False)
    with pytest.raises(HTTPException) as exc:
        api.sales()
    assert exc.value.status_code == 409


def test_remote_context_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["controller.py", "inject", "crash"])

    def context(*args: str) -> str:
        assert args[:2] == ("context", "inspect")
        return "tcp://example.invalid"

    monkeypatch.setattr(controller, "docker", context)
    with pytest.raises(RuntimeError, match="local Docker Desktop"):
        controller.main()


def test_only_one_fault(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(controller, "active", lambda: {"name": "latency"})
    with pytest.raises(RuntimeError, match="Reset active fault"):
        controller.inject("database")
