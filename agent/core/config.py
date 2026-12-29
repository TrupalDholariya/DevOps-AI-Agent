from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENT_", extra="ignore")

    port: int = Field(default=8000, ge=1, le=65535)
    db_user: str = "intake"
    db_host: str = "agent-db"
    db_name: str = "agent"
    db_password: SecretStr | None = None
    token_file: Path | None = None
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
