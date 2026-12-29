import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from pydantic import ValidationError

from agent.api.health import router
from agent.core.config import Settings
from agent.core.logging import logging_config


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    logging.getLogger("agent").info("Agent API starting")
    yield


app = FastAPI(title="DevOps Agent", lifespan=lifespan)
app.include_router(router)


def main() -> None:
    try:
        settings = Settings(_env_file=".env", _env_file_encoding="utf-8")
    except ValidationError as exc:
        details = [
            f"AGENT_{str(error['loc'][0]).upper()}: {error['msg']}"
            for error in exc.errors()
        ]
        raise SystemExit("Invalid configuration: " + ", ".join(details)) from None

    uvicorn.run(
        app,
        host="127.0.0.1",
        port=settings.port,
        log_config=logging_config(settings.log_level),
    )


if __name__ == "__main__":
    main()
