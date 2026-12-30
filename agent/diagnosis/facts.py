"""Turn sanitized MCP samples into facts. Keep original revision-local E numbers."""
from datetime import datetime, timezone
import re

from agent.evidence.common import SERVICES
from .evidence import registry

# Measurement comparisons only. Alert duration and traffic gates remain in Prometheus.
MEMORY = .8
RESTARTS = 3
ERROR = .1
LATENCY = 2
WINDOW = 30


def utc(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        # Docker may supply nanosecond precision. Python 3.10 parses microseconds.
        value = re.sub(r"(\.\d{6})\d+", r"\1", value)
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00").replace(" UTC", "+00:00"))
        return stamp.astimezone(timezone.utc) if stamp.tzinfo else None
    except (ValueError, OverflowError):
        return None


def timed_log(line: dict | str, start: datetime | None, end: datetime | None) -> dict:
    if isinstance(line, str):
        match = re.match(r"^(\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:\.\d+)?(?: UTC|Z|[+-]\d\d:\d\d))", line)
        stamp = utc(match[1]) if match else None
        event = {"message": line[match.end():].strip() if match else line}
    else:
        event = line.copy()
        stamp = utc(event.pop("timestamp", None))
    timing = "unknown"
    if stamp and start and (end is None or end >= start):
        if stamp < start:
            timing = "before_incident"
        elif end and stamp > end:
            timing = "after_incident"
        else:
            timing = "during_incident"
        event["seconds_from_start"] = round((stamp - start).total_seconds(), 3)
    if stamp:
        event["utc"] = stamp.isoformat()
    return {"timing": timing, **event}


def metric_fact(metric: str, samples: dict) -> tuple[dict, bool]:
    if metric == "memory":
        value = max(samples.values())
        return {"percent_of_container_limit": round(value * 100, 2),
                "threshold_percent": MEMORY * 100, "above_threshold": value > MEMORY}, value > MEMORY
    if metric == "restarts":
        count = max(samples.values())
        if not float(count).is_integer():
            raise ValueError("invalid process change count")
        return {"max_process_start_changes": int(count), "window_seconds": 120,
                "threshold": RESTARTS, "threshold_met": count >= RESTARTS}, count >= RESTARTS
    if metric not in ("error_rate", "latency"):
        raise ValueError("unknown metric")
    errors = metric == "error_rate"
    threshold = ERROR if errors else LATENCY
    scale = 100 if errors else 1
    key = "http_5xx_percent" if errors else "p95_seconds"
    values = {route: round(value * scale, 4) for route, value in samples.items()}
    return {key: values, "window_seconds": WINDOW, "threshold": threshold * scale}, any(
        value > threshold for value in samples.values())


def normalize(rows: list[dict], revision: int, start: str | None = None,
              end: str | None = None) -> dict[str, dict]:
    """Typed by source and operation. Never trust payload fields as operation names."""
    facts = {}
    for number, row in enumerate(rows, 1):
        if row.get("revision") != revision or row.get("source") not in ("docker", "database", "metrics"):
            continue
        args = row["arguments"]
        target = args.get("service", "database")
        if target not in SERVICES:
            continue
        source = row["source"]
        operation = {"docker": "kind", "metrics": "metric", "database": "check"}[source]
        kind = args[operation]
        key = f"E{number}"
        fact = {"target": target, "source": source, "kind": kind}
        facts[key] = fact
        if row.get("truncated"):
            fact["truncated"] = True
        try:
            data = registry([row], revision).get("E1", {}).get("data")
            if not data:
                if kind == "logs" and row.get("status") == "ok" and not row.get("truncated"):
                    del facts[key]
                    continue
                raise ValueError("missing data")
            important = False
            if source == "metrics":
                data, important = metric_fact(kind, data[kind])
            elif source == "docker" and kind == "logs":
                data = [timed_log(line, utc(start), utc(end)) for line in data]
                important = any(line["timing"] == "during_incident" for line in data)
            elif source == "docker" and kind == "status":
                state = data["status"]
                if state not in ("running", "paused", "restarting", "created", "exited", "dead", "removing"):
                    raise ValueError("unknown container state")
                data = {"container_state": state, "health": data.get("health"),
                        "exit_code": data.get("exit"), "oom_killed": data.get("oom"),
                        "docker_restart_count": data.get("restarts")}
                important = state != "running" or data["health"] == "unhealthy"
            elif source == "docker" and kind == "image":
                stamp = utc(data.get("started_at"))
                data = {"image": data["image"], "running": data.get("running"),
                        "started_at": stamp.isoformat() if stamp else None}
            elif source == "database":
                if data.get("reachable") is False:
                    data, important = {"reachable": False}, True
                else:
                    names = {"health": ("correct_database", "read_only"),
                             "connections": ("total", "active", "capacity"),
                             "locks": ("waiting",), "transactions": ("commits", "rollbacks", "deadlocks")}
                    data = dict(zip(names[kind], data[kind], strict=True))
                    data.pop("read_only", None)  # Describes only our diagnostic session.
                    important = kind == "locks" and data["waiting"] > 0
            else:
                raise ValueError("unsupported observation")
            fact["data"] = data
            if kind in ("image", "error_rate"):
                observed = utc(row.get("observed_at"))
                if observed:
                    fact["observed_at"] = observed.isoformat()
            if important:
                fact["important"] = True
        except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
            fact["unavailable"] = True
    return facts


def observations(facts: dict[str, dict]) -> dict:
    # The model cannot remove observations, even by returning an empty response.
    if not facts:
        return {"collection": {"unavailable": True, "reason": "No usable evidence collected"}}
    return dict(sorted(facts.items(), key=lambda item: not item[1].get("important")))
