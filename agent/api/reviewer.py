"""Local reviewer. HTTP requests record decisions and never run the workflow."""
import hmac
import json
import logging
import os
import re
import secrets
import time
from html import escape
from typing import Annotated
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from psycopg import Error
from pydantic import BaseModel, Field, SecretStr, ValidationError
from starlette.concurrency import run_in_threadpool

from agent.core.config import Settings
from agent.worker.db import connect
from agent.workflow.review import Decision, Source, decide, pending

HOST = "127.0.0.1:8002"
ORIGIN = f"http://{HOST}"
COOKIE = "agent_review_session"
SESSION_SECONDS = 1800
log = logging.getLogger(__name__)


class Submission(BaseModel, extra="forbid"):
    incident_id: Annotated[int, Field(gt=0, le=2147483647)]
    revision: Annotated[int, Field(gt=0, le=2147483647)]
    proposal_id: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
    decision: Decision
    csrf: Annotated[str, Field(min_length=43, max_length=43)]


async def payload(request: Request, media_type: str) -> dict:
    if request.headers.get("content-type", "").split(";", 1)[0].strip() != media_type:
        raise HTTPException(415, "Unsupported content type")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4096:
            raise HTTPException(413, "Request too large")
        body.extend(chunk)
    try:
        if media_type == "application/json":
            value = json.loads(body)
            if isinstance(value, dict):
                return value
        else:
            values = parse_qs(body.decode(), keep_blank_values=True, max_num_fields=8)
            if all(len(items) == 1 for items in values.values()):
                return {key: items[0] for key, items in values.items()}
    except ValueError:
        pass
    raise HTTPException(400, "Invalid request")


def page(title: str, body: str) -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{title}</title><style>
body {{font: 1rem system-ui,sans-serif; margin: 2rem auto; max-width: 60rem; padding: 0 1rem}}
article {{border-top: 1px solid #9ca3af; padding: 1rem 0 2rem}}
pre {{white-space: pre-wrap; overflow-wrap: anywhere; background: #f3f4f6; padding: 1rem}}
dd {{overflow-wrap: anywhere}} button, input {{font: inherit; padding: .4rem .7rem}}
</style></head><body><main><h1>{title}</h1>{body}</main></body></html>""")


def text(value: object) -> str:
    return escape(str(value) if value is not None else "Unavailable")


def block(value: object) -> str:
    return f"<pre>{text(json.dumps(value, ensure_ascii=False, indent=2))}</pre>"


def proposal(item: dict, csrf: str) -> str:
    assessment, shown = item["assessment"], item["display"]
    model, expected = assessment["model"], assessment["expected"]
    observations = assessment["observations"]
    important = {key: observations[key] for key in assessment["important_ids"] if key in observations}
    fields = {
        "Service": shown["service"],
        "Proposed action": item["action"].replace("real_restart", "Real restart").replace("simulate_", "Simulate ").capitalize(),
        "Target": assessment["target"],
        "Container ID": expected["container_id"],
        "Current image": expected["image_id"],
        "Rollback image": assessment["rollback_image"] or "Not applicable",
        "Proposal revision": item["revision"],
        "Expires": item["expires_at"].isoformat(),
        "Risk": shown["risk"],
    }
    inputs = {"incident_id": item["incident_id"], "revision": item["revision"],
              "proposal_id": item["proposal_id"], "csrf": csrf}
    details = "".join(f"<dt>{label}</dt><dd>{text(value)}</dd>" for label, value in fields.items())
    hidden = "".join(f'<input type="hidden" name="{name}" value="{text(value)}">'
                     for name, value in inputs.items())
    return f"""<article><h2>Incident {text(item["incident_id"])}</h2><dl>{details}</dl>
<h3>Diagnosis</h3><p>{text(model["root_cause"])}</p><p>{text(model["reasoning_summary"])}</p>
<p>Supporting evidence {text(", ".join(model["evidence_for"]) or "None")}.
Opposing evidence {text(", ".join(model["evidence_against"]) or "None")}.</p>
<h3>Important observations</h3>{block(important) if important else "<p>None flagged.</p>"}
<details><summary>Evidence and logs</summary>{block(shown["alerts"])}
{''.join(f"<h3>E{index}</h3>{block(row)}" for index, row in enumerate(shown["evidence"], 1))}
</details><form method="post" action="/decision">{hidden}
<button name="decision" value="approve">Approve</button>
<button name="decision" value="reject">Reject</button></form></article>"""


def create_app(settings: Settings, credential: SecretStr | None, actor: str) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    key = secrets.token_bytes(32)

    def sign(value: str) -> str:
        return hmac.digest(key, value.encode(), "sha256").hex()

    def session(request: Request) -> str:
        value = request.cookies.get(COOKIE, "")
        match = re.fullmatch(r"(\d{1,12})\.([A-Za-z0-9_-]{43})\.([a-f0-9]{64})", value)
        if match:
            expires, csrf, signature = match.groups()
            if time.time() < int(expires) and hmac.compare_digest(signature, sign(f"{expires}.{csrf}")):
                return csrf
        raise HTTPException(401, "Sign in to review proposals")

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        if request.method == "POST" and request.url.path == "/login":
            # Never log form data, cookies, URL queries or arbitrary referrer paths.
            referer = request.headers.get("referer")
            if referer:
                referer = referer.split("?", 1)[0].split("#", 1)[0]
                if referer not in (ORIGIN + "/", ORIGIN + "/login"):
                    referer = "[other]"
            logging.getLogger("uvicorn.error").info(
                "Review login Origin=%r Referer=%r Host=%r",
                request.headers.get("origin"), referer, request.headers.get("host"))
        if request.headers.get("host") != HOST:
            return JSONResponse({"detail": "Invalid review host"}, status_code=400)
        if request.method == "POST" and request.headers.get("origin") != ORIGIN:
            return JSONResponse({"detail": "Invalid review origin"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        # Chrome sends Origin: null for form POSTs under no-referrer.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
            "frame-ancestors 'none'; base-uri 'none'"
        )
        return response

    @app.exception_handler(Error)
    async def database_error(request: Request, exc: Error) -> JSONResponse:
        log.error("Reviewer database request failed (%s)", type(exc).__name__)
        return JSONResponse({"detail": "Review database unavailable"}, status_code=503)

    @app.get("/login", response_class=HTMLResponse)
    def login_page() -> HTMLResponse:
        return page("Reviewer sign-in", """<form method="post" action="/login">
<label>Reviewer credential <input type="password" name="credential"
autocomplete="current-password" required></label> <button>Sign in</button></form>""")

    @app.post("/login")
    async def login(request: Request) -> RedirectResponse:
        values = await payload(request, "application/x-www-form-urlencoded")
        supplied = values.get("credential", "")
        if (settings.db_user != "agent_reviewer" or not credential
                or not credential.get_secret_value() or not re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", actor)
                or not hmac.compare_digest(supplied.encode(), credential.get_secret_value().encode())):
            raise HTTPException(401, "Invalid reviewer credential")
        value = f"{int(time.time()) + SESSION_SECONDS}.{secrets.token_urlsafe(32)}"
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(COOKIE, f"{value}.{sign(value)}", max_age=SESSION_SECONDS,
                            httponly=True, samesite="strict")
        return response

    @app.get("/", response_class=HTMLResponse)
    def review_page(request: Request):
        try:
            csrf = session(request)
        except HTTPException:
            return RedirectResponse("/login", status_code=303)
        with connect(settings) as db:
            items = pending(db)
        body = "".join(proposal(item, csrf) for item in items) or "<p>No proposals await review.</p>"
        return page("Incident review", "<p>Check the action mode before approving. Real restarts affect local ShopKart.</p>" + body)

    @app.get("/api/proposals")
    def proposals(request: Request) -> dict:
        csrf = session(request)
        with connect(settings) as db:
            return {"csrf": csrf, "proposals": jsonable_encoder(pending(db))}

    def record(data: Submission, source: Source) -> bool:
        with connect(settings) as db:
            return decide(db, data.incident_id, data.revision, data.decision,
                          proposal_id=data.proposal_id, actor=actor, source=source)

    async def submit(request: Request, source: Source, media_type: str) -> None:
        csrf = session(request)
        values = await payload(request, media_type)
        try:
            data = Submission.model_validate(values)
        except ValidationError:
            raise HTTPException(400, "Invalid decision") from None
        if not hmac.compare_digest(csrf.encode(), data.csrf.encode()):
            raise HTTPException(403, "Invalid review session token")
        if not await run_in_threadpool(record, data, source):
            raise HTTPException(409, "Proposal expired, changed, or already decided")

    @app.post("/decision")
    async def page_decision(request: Request) -> RedirectResponse:
        await submit(request, "page", "application/x-www-form-urlencoded")
        return RedirectResponse("/", status_code=303)

    @app.post("/api/decisions", status_code=201)
    async def api_decision(request: Request) -> dict:
        await submit(request, "api", "application/json")
        return {"status": "recorded"}

    return app


app = create_app(Settings(), SecretStr(os.getenv("REVIEWER_WEB_CREDENTIAL", "")),
                 os.getenv("REVIEWER_ACTOR", "local-reviewer"))
