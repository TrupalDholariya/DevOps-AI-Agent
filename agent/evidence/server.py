"""Run one MCP server per source with isolated credentials."""
import asyncio
import inspect
import json
import logging
import os
import re
import socket
from typing import Any, Literal

import httpx
import psycopg
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from .common import Service, bounded, clean, read

SQL = {
    "health": "SELECT current_database() = %s, current_setting('transaction_read_only')",
    "connections": """SELECT count(*), count(*) FILTER (WHERE state='active'),
        current_setting('max_connections')::int FROM pg_stat_activity WHERE datname=%s""",
    "locks": """SELECT count(*) FROM pg_locks l JOIN pg_database d ON l.database=d.oid
        WHERE NOT granted AND d.datname=%s""",
    "transactions": "SELECT xact_commit,xact_rollback,deadlocks FROM pg_stat_database WHERE datname=%s",
}


async def database(check: Literal["health", "connections", "locks", "transactions"]) -> dict[str, Any]:
    try:
        async with await psycopg.AsyncConnection.connect(
            host="db", dbname="shop", user="shop_evidence", password=os.environ["SHOP_READ_PASSWORD"],
            connect_timeout=3, options="-c statement_timeout=3000 -c default_transaction_read_only=on",
        ) as conn:
            row = await (await conn.execute(SQL[check], ("shop",))).fetchone()
            return bounded({check: row})
    except psycopg.OperationalError:
        return bounded({"reachable": False, "check": check})


async def docker(service: Service, kind: Literal["status", "logs", "image"]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=5, trust_env=False) as c:
        return bounded(json.loads(await read(c, f"http://socket-proxy:8000/{service}/{kind}", 524288)))


def queries(service: str) -> dict[str, str]:
    if service not in ("api", "payment"):
        raise ValueError("unsupported target")
    target = f'job="shopkart",instance="{service}:8000"'
    requests = "shopkart_http_requests_total{" + target
    total = "sum by(route)(increase(" + requests + "}[30s]))"
    errors = "sum by(route)(increase(" + requests + ',status=~"5.."}[30s]))'
    return {
        "error_rate": f"({errors} or 0 * {total}) / {total}",
        "latency": "histogram_quantile(0.95,sum by(route,le)(rate("
                   "shopkart_http_request_duration_seconds_bucket{" + target + "}[30s])))",
        "memory": "shopkart_memory_ratio{" + target + "}",
        "restarts": "changes(shopkart_start_seconds{" + target + "}[2m])",
    }


def recovery_query(service: str, metric: str) -> str:
    if service not in ("api", "payment"):
        raise ValueError("Unknown reporter")
    labels = f'job="shopkart",instance="{service}:8000"'
    if metric == "traffic":
        counter = "shopkart_http_requests_total{" + labels + "}"
        return ("sum by(route)(increase(" + counter + "[30s])) and on(route) "
                "max by(route)(time()-timestamp(" + counter + ") <= 6)")
    series = {"availability": "up", "database_up": "shopkart_db_up"}[metric] + "{" + labels + "}"
    return f"{series} and (time()-timestamp({series}) <= 6)"


async def metrics(service: Literal["api", "payment"],
                  metric: Literal["error_rate", "latency", "memory", "restarts",
                                "availability", "database_up", "traffic"]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=4, trust_env=False) as c:
        url = httpx.URL("http://prometheus:9090/api/v1/query",
                        params={"query": queries(service).get(metric) or recovery_query(service, metric)})
        body = json.loads(await read(c, str(url)))
        if body.get("status") != "success" or body.get("warnings"):
            raise ValueError("Incomplete monitoring response")
        result = body["data"]["result"]
        return bounded({metric: [{"route": clean(r["metric"].get("route", "")),
                                  "value": clean(r["value"][1])} for r in result]})


async def github(kind: Literal["commits", "diff"], sha: str = "") -> dict[str, Any]:
    repo = os.getenv("EVIDENCE_REPO", "")
    if not re.fullmatch(r"[\w-]+/[\w-][\w.-]*", repo):
        return bounded({"configured": False})
    if kind == "diff" and not re.fullmatch("[0-9a-f]{40}", sha):
        raise ValueError("invalid commit")
    headers = {}
    if token := os.getenv("EVIDENCE_TOKEN"):
        headers["Authorization"] = "Bearer " + token
    path = "?per_page=10" if kind == "commits" else "/" + sha
    async with httpx.AsyncClient(timeout=9, headers=headers, trust_env=False) as c:
        data = json.loads(await read(c, f"https://api.github.com/repos/{repo}/commits{path}", 1048576))
        if kind == "commits":
            return bounded([{"sha": item["sha"], "date": clean(item["commit"]["author"]["date"]),
                             "message": clean(item["commit"]["message"])} for item in data[:10]
                            if re.fullmatch("[0-9a-f]{40}", item["sha"])])
        return bounded([{"file": clean(item["filename"]), "patch": clean(item.get("patch", ""))}
                        for item in data["files"]])


TOOLS = {"docker": docker, "database": database, "metrics": metrics, "github": github}


class EvidenceServer(FastMCP):
    """Refuse extra arguments before SDK coercion. Never echo exceptions to callers."""

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        try:
            if name != self.name or name not in TOOLS:
                raise ValueError("unknown tool")
            inspect.signature(TOOLS[name]).bind(**arguments)
            return await asyncio.wait_for(super().call_tool(name, arguments),
                                          10 if name == "github" else 6)
        except Exception as exc:
            logging.warning("Evidence request refused or failed: %s %s", self.name, type(exc).__name__)
            raise ToolError("Invalid request or unavailable evidence") from None


def create(source: str, host: str = "127.0.0.1") -> FastMCP:
    server = EvidenceServer(source, host=host, stateless_http=True, json_response=True,
                     log_level="WARNING", max_request_body_size=8192)
    server.add_tool(TOOLS[source], annotations=ToolAnnotations(readOnlyHint=True))
    return server


if __name__ == "__main__":
    source = os.environ["SOURCE"]
    # Listen only on the worker-facing network, even on dual-homed containers.
    create(source, socket.gethostbyname("mcp-" + source)).run(transport="streamable-http")
