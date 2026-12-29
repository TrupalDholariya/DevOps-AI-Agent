import json
import logging
import os
import time
import traceback
from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError, InterfaceError
from . import metrics

logging.basicConfig(level=logging.INFO, format="%(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("shopkart")


def local() -> bool:
    return os.getenv("SHOPKART_LOCAL") == "1"


def application(service: str, version: str) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def access(request: Request, call_next):
        try:
            rid = str(UUID(request.headers.get("X-Request-ID", "")))
        except ValueError:
            rid = str(uuid4())
        request.state.request_id = rid
        start = time.monotonic()
        event = {"service": service, "version": version, "request_id": rid,
                 "method": request.method, "path": request.url.path}
        request.state.event = event
        tracked = request.url.path not in ("/metrics", "/health/live", "/health/ready")
        if tracked:
            metrics.active.inc()
        try:
            response = await call_next(request)
        except (OperationalError, InterfaceError):
            metrics.db_errors.inc()
            event.update(error="database unavailable")
            response = JSONResponse({"detail": "Database unavailable"}, 503)
        except Exception as exc:
            event.update(error=type(exc).__name__, traceback=traceback.format_tb(exc.__traceback__))
            response = JSONResponse({"detail": "Internal error"}, 500)
        finally:
            if tracked:
                metrics.active.dec()
        if tracked:
            route = getattr(request.scope.get("route"), "path", "unknown")
            metrics.requests.labels(route, str(response.status_code)).inc()
            metrics.duration.labels(route).observe(time.monotonic() - start)
        response.headers["X-Request-ID"] = rid
        level = logging.ERROR if response.status_code >= 500 else logging.INFO
        event.update(timestamp=datetime.now(timezone.utc).isoformat(), level=logging.getLevelName(level),
                     status_code=response.status_code, duration_ms=round((time.monotonic()-start)*1000, 2))
        log.log(level, json.dumps(event))
        return response

    app.get("/metrics", include_in_schema=False)(metrics.expose)

    @app.get("/health/live")
    def live() -> dict:
        return {"status": "alive"}

    return app
