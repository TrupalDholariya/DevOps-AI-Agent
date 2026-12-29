from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENT_", extra="ignore")

    port: int = Field(default=8000, ge=1, le=65535)
    poll_seconds: float = Field(default=2, gt=0)
    lease_seconds: int = Field(default=60, ge=3)
    heartbeat_seconds: float = Field(default=15, gt=0)
    max_recoveries: int = Field(default=3, ge=0)
    step_limit: int = Field(default=20, ge=1)
    total_steps: int = Field(default=40, ge=1)
    db_user: str = "intake"
    db_host: str = "agent-db"
    db_name: str = "agent"
    db_password: SecretStr | None = None
    token_file: Path | None = None
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
