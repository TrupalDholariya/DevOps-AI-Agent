from pathlib import Path
from unittest.mock import patch

import pytest

from agent.main import main


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("AGENT_PORT", raising=False)
    monkeypatch.delenv("AGENT_LOG_LEVEL", raising=False)


def test_local_binding_and_defaults() -> None:
    with patch("agent.main.uvicorn.run") as run:
        main()
    assert run.call_args.kwargs["host"] == "127.0.0.1"
    assert run.call_args.kwargs["port"] == 8000


def test_environment_overrides_file(monkeypatch: pytest.MonkeyPatch) -> None:
    Path(".env").write_text("AGENT_PORT=9000\nAGENT_LOG_LEVEL=DEBUG", encoding="utf-8")
    monkeypatch.setenv("AGENT_PORT", "9001")
    with patch("agent.main.uvicorn.run") as run:
        main()
    assert run.call_args.kwargs["port"] == 9001
    assert run.call_args.kwargs["log_config"]["root"]["level"] == "DEBUG"


def test_invalid_port_stops_startup() -> None:
    Path(".env").write_text("AGENT_PORT=65536", encoding="utf-8")
    with patch("agent.main.uvicorn.run") as run:
        with pytest.raises(SystemExit, match="AGENT_PORT: .*65535"):
            main()
    run.assert_not_called()
