"""Groq chat transport. Quotas are observations, never plan constants."""
import asyncio
import re
import time
from dataclasses import dataclass, field

import httpx

from .provider import Options, Reply
from .service import Diagnosis


def response_format(refresh: bool) -> dict:
    diagnosis = Diagnosis.model_json_schema()
    diagnosis["required"] = list(diagnosis["properties"])
    diagnosis["properties"]["target_service"].pop("default", None)
    variants = [diagnosis]
    for op in (("read", "refresh") if refresh else ("read",)):
        variants.append(dict(type="object", additionalProperties=False, required=[op],
                             properties={op: dict(type="array", items=dict(type="string"))}))
    schema = dict(type="object", additionalProperties=False, required=["result"],
                  properties={"result": {"anyOf": variants}})
    return dict(type="json_schema", json_schema=dict(name="investigation", strict=True, schema=schema))


def seconds(value: str) -> float:
    if re.fullmatch(r"\d+(?:\.\d+)?", value):
        return float(value)
    parts = re.findall(r"(\d+(?:\.\d+)?)(ms|s|m|h|d)", value)
    if not parts or "".join(n + unit for n, unit in parts) != value:
        raise ValueError("unknown quota duration")
    return sum(float(n) * {"ms": .001, "s": 1, "m": 60, "h": 3600, "d": 86400}[u]
               for n, u in parts)


@dataclass
class Quota:
    headers: dict[str, str] = field(default_factory=dict)
    observed: float = 0

    def update(self, headers: httpx.Headers) -> None:
        self.headers = {k: v for k, v in headers.items()
                        if k.startswith("x-ratelimit-") or k == "retry-after"}
        self.observed = time.time()

    def delay(self, tokens: int) -> float:
        prefix = "x-ratelimit-"
        wait = seconds(self.headers.get("retry-after", "0"))
        for resource, cost in (("requests", 1), ("tokens", tokens)):
            remaining = self.headers.get(prefix + "remaining-" + resource)
            limit = self.headers.get(prefix + "limit-" + resource)
            if limit and int(limit) < cost:
                raise ValueError("request exceeds account limit")
            if remaining is not None and int(remaining) < cost:
                wait = max(wait, seconds(self.headers.get(prefix + "reset-" + resource, "")))
        return max(0, self.observed + wait - time.time())


class Groq:
    def __init__(self, options: Options, quota: Quota, transport: httpx.AsyncBaseTransport | None = None):
        self.options, self.quota, self.transport = options, quota, transport

    async def generate(self, system: str, observations: str, cap: int) -> Reply:
        key = self.options.groq_api_key
        if not key or not key.get_secret_value().strip():
            return Reply(finish="missing_key")
        model = self.options.model_name
        body = dict(model=model, max_completion_tokens=cap, temperature=0,
                    response_format=response_format('"refresh"' in system),
                    messages=[dict(role="system", content=system),
                              dict(role="user", content=observations)])
        if "gpt-oss" in model:
            body.update(reasoning_effort="low", include_reasoning=False)
        await asyncio.sleep(self.quota.delay(len((system + observations).encode()) + cap + 128))
        async with httpx.AsyncClient(transport=self.transport, trust_env=False, timeout=35) as client:
            response = await client.post("https://api.groq.com/openai/v1/chat/completions",
                                         headers={"Authorization": "Bearer " + key.get_secret_value()},
                                         json=body)
        self.quota.update(response.headers)
        if response.status_code == 429:
            return Reply(finish="rate_limit", retry_after=seconds(response.headers.get("retry-after", "1")))
        if response.status_code >= 500:
            return Reply(finish="unavailable", retry_after=1)
        if response.status_code != 200:
            return Reply(finish="provider_error")
        data = response.json()
        choice, usage = data["choices"][0], data["usage"]
        finish = {"stop": "stop", "length": "truncated"}.get(choice["finish_reason"], "invalid_finish")
        return Reply(choice["message"].get("content") or "", finish,
                     int(usage["prompt_tokens"]), int(usage["completion_tokens"]),
                     (usage.get("completion_tokens_details") or {}).get("reasoning_tokens"), wrapped=True)
