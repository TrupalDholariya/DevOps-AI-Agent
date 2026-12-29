"""Expose only operational fields from this revision's MCP snapshot."""
import json
import re

from agent.evidence.common import scrub

MARKER = re.compile(r"(?i)\b(?:fault|scenario|chaos|pytest|injected)\b|test_|expected|bad.release|"
                    r"payment_failure|search_delay|report_memory|shipping_region|sk_")


def logs(data: dict | str) -> list:
    # The MCP size guard can return a partial JSON-encoded envelope.
    if isinstance(data, str):
        try:
            raw, _ = json.JSONDecoder().raw_decode(data[data.index('": "') + 3:] + '"')
        except ValueError:
            return []
    else:
        raw = data.get("logs", "")
    events = []
    for line in raw.splitlines():
        if MARKER.search(line) or "[REDACTED]" in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            # Preserve plain operational errors as untrusted text.
            if not line.lstrip().startswith(("{", "[")) and re.search("error|failed|exception|delete", line, re.I):
                events.append(line[:160])
            continue
        if isinstance(event, dict) and (event.get("error") or event.get("level") == "ERROR"):
            events.append({k: event[k] for k in ("timestamp", "path", "error", "status_code") if k in event})
    return events[-2:]


def registry(rows: list[dict], revision: int) -> dict[str, dict]:
    result = {}
    for index, row in enumerate(rows, 1):
        if row.get("revision") != revision or row.get("status") != "ok":
            continue
        source, args, data = row["source"], row["arguments"], scrub(row.get("data"))
        if source not in ("docker", "metrics", "database") or not data:
            continue
        if args.get("kind") == "logs":
            data = logs(data)
        elif not isinstance(data, dict):
            continue
        elif source == "metrics":
            metric = args["metric"]
            samples = {}
            for sample in data.get(metric, []):
                try:
                    value = float(sample["value"])
                except (TypeError, ValueError, KeyError):
                    continue
                if 0 <= value < 1e9:
                    route = sample["route"] or "max"
                    samples[route] = max(samples.get(route, 0), value)
            data = {metric: samples} if samples else {}
        elif source == "docker":
            data.pop("id", None)
        if data and not MARKER.search(json.dumps(data)):
            result[f"E{index}"] = {"target": args.get("service", source), "data": data}
    return result
