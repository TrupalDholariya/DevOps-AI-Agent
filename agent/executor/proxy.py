"""Private, fixed Docker verbs. Never forward caller paths, bodies or headers."""
import asyncio
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException

from agent.dependencies import dependencies, healthy
from agent.evidence.common import Service
from agent.evidence.proxy import inspect
from . import enabled
from .state import identity, operation

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)


@app.post("/{service}/{verb}")
async def apply(service: Service, verb: Literal["start", "restart"], expected: dict) -> dict:
    if not enabled():
        raise HTTPException(403, "Disabled")
    try:
        for name in dependencies(service, set()):
            if not healthy(await asyncio.wait_for(inspect(name, "status"), 5)):
                raise HTTPException(409, "Dependency unavailable")
        live = identity(service, await asyncio.wait_for(inspect(service, "status"), 5))
        if expected != live or operation(live) != verb:
            raise HTTPException(409, "Target changed or operation denied")
        path = f"/containers/{live['container_id']}/{verb}"
        transport = httpx.AsyncHTTPTransport(uds="/var/run/docker.sock", retries=0)
        async with httpx.AsyncClient(transport=transport, base_url="http://docker",
                                     timeout=20, trust_env=False) as client:
            response = await client.post(path)
            if response.status_code != 204:
                raise HTTPException(502, "Unexpected engine result")
        return {"applied": True}
    except (ValueError, KeyError, httpx.HTTPError, asyncio.TimeoutError):
        raise HTTPException(502, "Engine unavailable") from None
