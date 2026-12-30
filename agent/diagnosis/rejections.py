"""Bounded evaluation diagnostics. Never serialize Pydantic input or exception context."""
import json
import re

from pydantic import ValidationError

from agent.evidence.common import SENSITIVE

MAX_BYTES = 4096
MAX_ERRORS = 12
PRIVATE = re.compile(r"(?i)gsk_|[^\s@]+@[^\s@]+\.[^\s@]+|-----BEGIN|authorization|cookie")
RULES = {
    "citation in prose": ["root_cause", "reasoning_summary"],
    "duplicate citation": ["evidence_for", "evidence_against"],
    "unlisted evidence reference": ["root_cause", "reasoning_summary"],
    "unsupported diagnosis": ["root_cause", "evidence_for"],
    "unsafe fallback": ["root_cause", "proposed_action"],
    "unsafe text": ["root_cause", "reasoning_summary"],
}


def sensitive(text: str) -> bool:
    return bool(SENSITIVE.search(text) or PRIVATE.search(text))


def safe_value(value: object) -> object:
    if isinstance(value, dict):
        return {k: safe_value(v) for k, v in value.items() if not sensitive(k)}
    if isinstance(value, list):
        return [safe_value(v) for v in value]
    if isinstance(value, str) and sensitive(value.replace("\x00", "")):
        return "[REDACTED]"
    return value


def validation_errors(exc: ValidationError) -> list[dict]:
    errors = []
    for error in exc.errors(include_input=False, include_url=False, include_context=False)[:MAX_ERRORS]:
        location = [str(part) if re.fullmatch(r"\w{1,48}", str(part)) and not sensitive(str(part))
                    else "[REDACTED]" for part in error["loc"]]
        message = error["msg"]
        rule = message.removeprefix("Value error, ")
        fields = [".".join(location)] if location else RULES.get(rule, ["$"])
        errors.append(dict(fields=fields, code=error["type"], message=message[:180]))
    return errors


def rejected(content: str, number: int, reason: str, errors: list[dict]) -> dict:
    # Parse first so escaped JSON keys and values are checked before clipping.
    try:
        decoded = json.loads(content)
        safe = safe_value(decoded)
        body = json.dumps(safe, ensure_ascii=True) if safe != decoded or sensitive(content) else content
    except (ValueError, TypeError, RecursionError):
        body = "[REDACTED]" if sensitive(content) or "\\u" in content else content
    raw = body.encode("utf-8", errors="replace")
    return dict(event="rejected", number=number, reason=reason,
                content=raw[:MAX_BYTES].decode("utf-8", errors="ignore"),
                redacted=body != content, clipped=len(raw) > MAX_BYTES, errors=errors[:MAX_ERRORS])
