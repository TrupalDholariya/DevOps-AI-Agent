"""Confirm an alert resolution with new read-only observations, never a cached proposal."""
import asyncio
import math

from agent.dependencies import connected, dependencies, healthy
from agent.diagnosis.facts import ERROR, LATENCY, MEMORY, RESTARTS
from agent.evidence.client import invoke
from agent.worker.queue import DB, Claim, audit, locked


async def confirm(db: DB, owner: Claim, service: str, alerts: list[dict]) -> bool:
    async def check(source: str, **args: str) -> dict:
        with locked(db, owner):
            audit(db, owner, "resolution_probe_started", source=source, arguments=args)
        ok = False
        try:
            try:
                result = await asyncio.wait_for(invoke(source, args), 6)
            except Exception as exc:
                raise ValueError("Evidence transport unavailable") from exc
            ok = (result.get("status") == "ok" and not result.get("truncated")
                  and isinstance(result.get("data"), dict))
            if not ok:
                raise ValueError("Missing observation")
            return result["data"]
        finally:
            with locked(db, owner):
                audit(db, owner, "resolution_probe_finished", source=source, arguments=args, ok=ok)

    async def metric(reporter: str, name: str, route: str = "") -> float:
        data = await check("metrics", service=reporter, metric=name)
        values = [float(row["value"]) for row in data[name] if row["route"] == route]
        if len(values) != 1 or not math.isfinite(values[0]) or values[0] < 0:
            raise ValueError("Missing or invalid metric")
        return values[0]

    async def observe() -> bool:
        if not alerts or any(a["status"] != "resolved" for a in alerts):
            return False
        routes = {a["labels"].get("route", "") for a in alerts}
        for name in [service, *dependencies(service, routes)]:
            if not healthy(await check("docker", service=name, kind="status")):
                return False
            if name == "database" and not connected(await check("database", check="health")):
                return False
        for alert in alerts:
            labels = alert["labels"]
            reporter = {"api:8000": "api", "payment:8000": "payment"}[labels["instance"]]
            if await metric(reporter, "availability") != 1:
                return False
            symptom = labels["alertname"]
            if symptom == "DatabaseConnectionFailure":
                if reporter != "api" or await metric(reporter, "database_up") != 1:
                    return False
            elif symptom in ("HighErrorRate", "HighLatency"):
                route = labels["route"]
                if not route or await metric(reporter, "traffic", route) < 4:
                    return False
                key, limit = ("error_rate", ERROR) if symptom == "HighErrorRate" else ("latency", LATENCY)
                if await metric(reporter, key, route) > limit:
                    return False
            elif symptom == "HighMemoryUsage":
                if await metric(reporter, "memory") > MEMORY:
                    return False
            elif symptom == "RepeatedRestarts":
                if await metric(reporter, "restarts") >= RESTARTS:
                    return False
            elif symptom != "ServiceDown":
                return False
        return True

    try:
        return await asyncio.wait_for(observe(), 20)
    except (KeyError, TypeError, ValueError, OverflowError, asyncio.TimeoutError):
        return False
