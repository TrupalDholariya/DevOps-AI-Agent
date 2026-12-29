import json
import re
from typing import Any
from typing import Literal

import httpx

Service = Literal["api", "payment", "database"]
SERVICES = {"api": "api", "payment": "payment", "database": "db"}
LIMIT = 16384
SENSITIVE = re.compile(
    r"(?i)password|passwd|pwd\b|secret|token|api[-_ ]?key|authorization|cookie|"
    r"bearer\s|private key|github_pat_|gh[pousr]_|sk-[\w-]{12}|://[^/\s]+@|"
    r"access[-_ ]?key|session[-_ ]?id|credential|xox[baprs]-|basic\s+[A-Za-z0-9+/=]{8,}|"
    r"eyJ[\w-]+\.[\w-]+\.|AKIA[A-Z0-9]{16}|[A-Za-z0-9+/=_-]{40,}"
)


def clean(value: str) -> str:
    if "PRIVATE KEY" in value.upper():
        return "[REDACTED]"
    return "\n".join("[REDACTED]" if SENSITIVE.search(line) else line
                     for line in value.replace("\x00", "").splitlines())


def scrub(value: Any) -> Any:
    """Recheck untrusted tool replies before checkpointing, including nested keys."""
    if isinstance(value, list):
        return [scrub(item) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if SENSITIVE.search(key):
                result["[REDACTED]"] = "[REDACTED]"
            elif key == "container_id":
                result[key] = item if re.fullmatch("[a-f0-9]{64}", str(item)) else "[REDACTED]"
            elif key in ("sha", "id"):
                pattern = "[a-f0-9]{40}" if key == "sha" else "sha256:[a-f0-9]{64}"
                result[key] = item if re.fullmatch(pattern, str(item)) else "[REDACTED]"
            else:
                result[key] = scrub(item)
        return result
    return clean(value) if isinstance(value, str) else value


def bounded(data: object) -> dict:
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
    if len(raw) <= LIMIT:
        return {"data": data, "truncated": False}
    return {"data": raw[:LIMIT // 2].decode(errors="ignore"), "truncated": True}


async def read(client: httpx.AsyncClient, path: str, cap: int = 262144) -> bytes:
    async with client.stream("GET", path, headers={"Accept-Encoding": "identity"}) as response:
        response.raise_for_status()
        body = bytearray()
        async for part in response.aiter_bytes(8192):
            if len(body) + len(part) > cap:
                raise ValueError("upstream size limit")
            body.extend(part)
        return bytes(body)
