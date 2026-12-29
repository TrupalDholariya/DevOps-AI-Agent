from psycopg import Connection
from psycopg.rows import dict_row, DictRow

from agent.core.config import Settings


def connect(settings: Settings) -> Connection[DictRow]:
    if not settings.db_password:
        raise ValueError("Missing database password")
    return Connection.connect(
        dbname=settings.db_name, host=settings.db_host, user=settings.db_user,
        password=settings.db_password.get_secret_value(), autocommit=True,
        row_factory=dict_row, connect_timeout=4,
        options="-c statement_timeout=10000 -c search_path=public,workflow",
    )
