"""Only this process can access the engine. Never forward caller URLs or headers."""
import asyncio
import json
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException

from .common import SERVICES, Service, clean, read

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)


def unpack(raw: bytes) -> str:
    chunks = []
    while raw:
        size = int.from_bytes(raw[4:8], "big")
        if len(raw) < size + 8 or raw[0] not in (1, 2):
            raise ValueError("invalid log frame")
        chunks.append(raw[8:8 + size])
        raw = raw[8 + size:]
    return clean(b"".join(chunks).decode(errors="replace"))


async def inspect(service: Service, kind: str) -> dict:
    name = SERVICES[service]
    path = f"/containers/shopkart-local-{name}-1"
    transport = httpx.AsyncHTTPTransport(uds="/var/run/docker.sock")
    async with httpx.AsyncClient(transport=transport, base_url="http://docker", timeout=3) as c:
        info = json.loads(await read(c, path + "/json"))
        labels = info["Config"]["Labels"]
        if (labels["com.docker.compose.project"] != "shopkart-local"
                or labels["com.docker.compose.service"] != name):
            raise ValueError("wrong container")
        if kind == "logs":
            raw = await read(c, f"/containers/{info['Id']}/logs?stdout=1&stderr=1&tail=100")
            return {"logs": unpack(raw)}
        if kind == "image":
            return {"image": clean(info["Config"]["Image"]), "id": info["Image"],
                    "running": info["State"]["Running"], "started_at": info["State"]["StartedAt"]}
        state = info["State"]
        return {"status": state["Status"], "exit": state["ExitCode"], "oom": state["OOMKilled"],
                "container_id": info["Id"], "id": info["Image"], "started_at": state["StartedAt"],
                "finished_at": state["FinishedAt"],
                "health": state.get("Health", {}).get("Status"), "restarts": info["RestartCount"]}


@app.get("/{service}/{kind}")
async def fetch(service: Service, kind: Literal["status", "logs", "image"]) -> dict:
    try:
        return await asyncio.wait_for(inspect(service, kind), 5)
    except Exception:
        raise HTTPException(502, "Container evidence unavailable") from None
