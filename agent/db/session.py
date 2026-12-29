from sqlalchemy import Engine, URL, create_engine

from agent.core.config import Settings


def database(settings: Settings) -> Engine:
    if not settings.db_password:
        raise ValueError("Missing database password")
    url = URL.create(
        "postgresql+psycopg", username=settings.db_user,
        password=settings.db_password.get_secret_value(),
        host=settings.db_host, database=settings.db_name,
    )
    return create_engine(
        url, hide_parameters=True, pool_timeout=3, pool_pre_ping=True,
        connect_args={"connect_timeout": 3, "options": "-c statement_timeout=4000"},
    )
