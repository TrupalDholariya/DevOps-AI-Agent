"""Pipe into the local worker to verify a firing checkpoint without exposing logs."""
import sys

from langgraph.checkpoint.postgres import PostgresSaver

from agent.core.config import Settings
from agent.worker.db import connect


def matches(case: str, evidence: list[dict]) -> bool:
    def sample(metric: str, threshold: float, route: str = "") -> bool:
        return any(float(row["value"]) > threshold and row["route"] == route
                   for entry in evidence if entry["arguments"].get("metric") == metric
                   for row in entry.get("data", {}).get(metric, []))

    def field(service: str, key: str, value: object) -> bool:
        return any(e["arguments"].get("service") == service and isinstance(e.get("data"), dict)
                   and e["data"].get(key) == value for e in evidence)

    if case == "bad-release":
        return field("api", "image", "shopkart:v2") and sample("error_rate", .1, "/products/{product_id}")
    if case == "configuration":
        return sample("error_rate", .1, "/shipping/estimate")
    if case == "payment":
        return sample("error_rate", .1, "/checkout") and sample("error_rate", .1, "/pay")
    if case == "database":
        return field("database", "status", "exited") and any(
            r["source"] == "database" and r.get("data", {}).get("reachable") is False for r in evidence)
    if case == "crash":
        return field("api", "status", "exited")
    if case == "latency":
        return sample("latency", 2, "/search")
    if case == "memory":
        return sample("memory", .8)
    return case == "restarts" and sample("restarts", 2)


if __name__ == "__main__":
    with connect(Settings()) as db:
        saver = PostgresSaver(db)
        for pair in sys.argv[1:]:
            case, incident = pair.split("=")
            config = {"configurable": {"thread_id": f"incident-{int(incident)}"}}
            for row in saver.list(config):
                state = row.checkpoint["channel_values"]
                if (any(a["status"] == "firing" for a in state.get("alerts", []))
                        and matches(case, state.get("evidence", []))):
                    print(case, incident, "verified")
                    break
            else:
                raise RuntimeError(f"Missing {case} evidence for incident {incident}")
