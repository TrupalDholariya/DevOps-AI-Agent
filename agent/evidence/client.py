"""Fixed collection plan. Calls run outside the job transaction."""
import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from agent.dependencies import ROUTE_REQUIRED, dependencies
from agent.worker.queue import Claim, DB, audit, locked
from .common import SERVICES, scrub

log = logging.getLogger(__name__)


def plan(service: str) -> list[tuple[str, dict]]:
    if service not in SERVICES:
        raise ValueError("unknown service")
    targets = [service] if service == "api" else [service, "api"]
    calls = [("docker", dict(service=s, kind=k)) for s in targets for k in ("status", "image", "logs")]
    # Collect status only for dependencies of the possible targets, including checkout.
    routes = {route for name, route in ROUTE_REQUIRED if name in targets}
    required = {dep for target in targets for dep in dependencies(target, routes)}
    for dependency in sorted(required):
        if dependency not in targets:
            calls.append(("docker", {"service": dependency, "kind": "status"}))
    calls += [("metrics", dict(service=s, metric=m)) for s in targets if s != "database"
              for m in ("error_rate", "latency", "memory", "restarts")]
    calls += [("database", dict(check=k)) for k in ("health", "connections", "locks", "transactions")]
    return calls + [("github", {"kind": "commits"})]


async def invoke(source: str, args: dict) -> dict:
    async with streamable_http_client(f"http://mcp-{source}:8000/mcp") as (rx, tx, _):
        async with ClientSession(rx, tx) as session:
            await session.initialize()
            response = await session.call_tool(source, args)
            if response.isError or not response.structuredContent:
                return {"status": "failed"}
            return {"status": "ok", **response.structuredContent}


async def collect(db: DB, owner: Claim, revision: int, service: str, *,
                  refresh: tuple[str, dict] | None = None, seconds: float = 30) -> list[dict]:
    if service not in SERVICES:
        with locked(db, owner):
            audit(db, owner, "evidence_rejected", revision=revision, reason="unknown_service")
        return []
    deadline = time.monotonic() + min(30, seconds)
    # Reserve space for per-call metadata and failure records in the checkpoint.
    remaining = 65536 - 8192
    results = []

    async def call(source: str, args: dict) -> dict:
        nonlocal remaining
        meta = dict(source=source, arguments=args, revision=revision)
        with locked(db, owner):
            audit(db, owner, "evidence_started", **meta)
        start = time.monotonic()
        try:
            timeout = min(10 if source == "github" else 6, deadline - start)
            result = await asyncio.wait_for(invoke(source, args), timeout)
            if result.get("status") == "ok":
                result = {"status": "ok", "data": scrub(result["data"]),
                          "truncated": result.get("truncated") is True}
            else:
                result = {"status": "failed"}
        except asyncio.TimeoutError:
            result = {"status": "timeout"}
        except Exception as exc:
            log.warning("Evidence unavailable: %s %s", source, type(exc).__name__)
            result = {"status": "failed"}
        if result.get("data") == {"configured": False}:
            result["status"] = "unconfigured"
        size = len(json.dumps(result.get("data", ""), ensure_ascii=False).encode())
        if size > remaining or size > 16384:
            result = {"status": "size_limit", "truncated": True}
            size = 0
        remaining -= size
        with locked(db, owner):
            audit(db, owner, "evidence_finished", **meta, status=result["status"],
                  duration_ms=int((time.monotonic()-start)*1000), size=size,
                  truncated=result.get("truncated", False))
        results.append({**meta, **result, "observed_at": datetime.now(timezone.utc).isoformat()})
        return result

    async def source_calls(source: str) -> None:
        for name, args in plan(service):
            if name == source:
                result = await call(name, args)
                if source == "github" and isinstance(result.get("data"), list) and result["data"]:
                    commit = result["data"][0]
                    sha = commit.get("sha") if isinstance(commit, dict) else None
                    if isinstance(sha, str) and re.fullmatch("[0-9a-f]{40}", sha):
                        await call(source, {"kind": "diff", "sha": sha})

    if refresh is not None:
        if refresh not in plan(service) or refresh[0] == "github":
            raise ValueError("Unsupported evidence refresh")
        await call(*refresh)
    else:
        await asyncio.gather(*(source_calls(s) for s in ("docker", "metrics", "database", "github")))
    return results
