import logging
from secrets import compare_digest

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import ValidationError
from sqlalchemy.exc import DataError, SQLAlchemyError

from agent.schemas.alertmanager import Notification
from agent.services.alert_intake import store

router = APIRouter()
logger = logging.getLogger("agent")
MAX_BYTES = 1024 * 1024


@router.post("/webhooks/alertmanager")
async def receive(request: Request) -> dict[str, int]:
    state = request.app.state
    if not state.token or state.engine is None:
        raise HTTPException(503, "Intake unavailable")
    auth = request.headers.get("authorization", "").encode()
    if not compare_digest(auth, b"Bearer " + state.token):
        raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate": "Bearer"})

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BYTES:
            raise HTTPException(413, "Request too large")
        body.extend(chunk)
    try:
        notification = Notification.model_validate_json(body)
        await run_in_threadpool(store, state.engine, notification)
    except (ValidationError, DataError):
        raise HTTPException(422, "Invalid notification") from None
    except SQLAlchemyError as exc:
        logger.error("Intake transaction failed (%s)", type(exc).__name__)
        raise HTTPException(503, "Intake unavailable") from None
    logger.info("Committed %d alert deliveries", len(notification.alerts))
    return {"received": len(notification.alerts)}
