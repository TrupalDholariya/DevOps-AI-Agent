from dataclasses import dataclass
from typing import Protocol

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Options(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", protected_namespaces=())
    model_name: str = Field(default="openai/gpt-oss-20b", pattern=r"^[\w./-]{1,100}$")
    groq_api_key: SecretStr | None = None
    diagnosis_timeout_seconds: float = Field(default=60, gt=0, le=180)
    diagnosis_max_model_calls: int = Field(default=3, ge=1, le=5)
    diagnosis_max_tool_calls: int = Field(default=4, ge=0, le=4)
    diagnosis_max_total_tokens: int = Field(default=7500, ge=1024, le=16000)


@dataclass(frozen=True)
class Reply:
    content: str = ""
    finish: str = "stop"
    prompt: int = 0
    completion: int = 0
    reasoning: int | None = None
    retry_after: float = 0
    wrapped: bool = False


class Provider(Protocol):
    async def generate(self, system: str, observations: str, cap: int) -> Reply: ...


class Fake:
    def __init__(self, *responses: Reply):
        self.responses = iter(responses)
        self.requests: list[tuple[str, str, int]] = []

    async def generate(self, system: str, observations: str, cap: int) -> Reply:
        self.requests.append((system, observations, cap))
        return next(self.responses)
