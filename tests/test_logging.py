import json
import logging

from agent.core.logging import JsonFormatter, logging_config


def test_json_logging() -> None:
    config = logging_config("INFO")
    for name in ("agent", "uvicorn.error", "uvicorn.access"):
        assert config["loggers"][name]["propagate"]
        record = logging.LogRecord(name, logging.INFO, __file__, 1, "line\n%s", ("two",), None)
        line = JsonFormatter().format(record)
        assert len(line.splitlines()) == 1
        event = json.loads(line)
        assert event["logger"] == name
        assert event["level"] == "INFO"
        assert event["message"] == "line\ntwo"
        assert event["timestamp"].endswith("+00:00")
