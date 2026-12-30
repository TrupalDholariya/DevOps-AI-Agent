"""Only the existing read-only evidence proxy supplies external inspections."""
import re

import httpx

from agent.evidence.common import SERVICES


def identity(service: str, data: dict) -> dict:
    if (service not in SERVICES or not re.fullmatch("[a-f0-9]{64}", str(data["container_id"]))
            or not re.fullmatch("sha256:[a-f0-9]{64}", str(data["id"]))):
        raise ValueError("Invalid container")
    return dict(service=service, image_id=data["id"], **{
        key: data.get(key) for key in ("container_id", "started_at", "finished_at",
                                       "status", "health", "exit", "oom", "restarts")})


def inspect(service: str) -> dict:
    if service not in SERVICES:
        raise ValueError("Forbidden service")
    response = httpx.get(f"http://socket-proxy:8000/{service}/status", timeout=6, trust_env=False)
    return identity(service, response.raise_for_status().json())


def operation(state: dict) -> str | None:
    if state["status"] == "exited":
        return "start"
    if state["status"] == "running" and state["health"] == "unhealthy":
        return "restart"
    return None


def transitioned(before: dict, after: dict) -> bool:
    return (all(before[k] == after[k] for k in ("service", "container_id", "image_id"))
            and after["status"] == "running" and bool(after["started_at"])
            and after["started_at"] != before["started_at"])
