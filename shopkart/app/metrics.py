import logging
import socket
import time
from pathlib import Path

from fastapi import Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

requests = Counter("shopkart_http_requests_total", "Completed requests", ["route", "status"])
duration = Histogram("shopkart_http_request_duration_seconds", "Request time", ["route"],
                     buckets=(.01, .05, .1, .25, .5, 1, 2, 4, 6, 10))
active = Gauge("shopkart_http_requests_in_progress", "Active business requests")
db_up = Gauge("shopkart_db_up", "Latest database readiness result")
db_up.set(float("nan"))
db_errors = Counter("shopkart_db_connection_errors_total", "Database interface and operational errors")
memory = Gauge("shopkart_memory_ratio", "Container memory usage divided by hard limit")
Gauge("shopkart_start_seconds", "Application start", ["container"]).labels(socket.gethostname()).set(time.time())


def expose() -> Response:
    root = Path("/sys/fs/cgroup")
    try:
        memory.set(int((root / "memory.current").read_text()) / int((root / "memory.max").read_text()))
    except (OSError, ValueError, ZeroDivisionError):
        memory.set(float("nan"))
        logging.getLogger("shopkart").warning("Container memory limit unavailable")
    return Response(generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})
