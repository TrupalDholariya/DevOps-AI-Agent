"""Run only as migration owner, including on existing PostgreSQL volumes."""
import os

from langgraph.checkpoint.postgres import PostgresSaver
from psycopg import sql

from agent.core.config import Settings
from agent.worker.db import connect


def setup() -> None:
    with connect(Settings()) as db:
        db.execute("SET search_path TO workflow")
        PostgresSaver(db).setup()
        with db.transaction():
            for role, key in (("agent_worker", "WORKER_PASSWORD"),
                              ("agent_reviewer", "REVIEWER_PASSWORD"),
                              ("agent_executor", "EXECUTOR_PASSWORD"),
                              ("agent_unlock", "UNLOCK_PASSWORD")):
                if key in ("EXECUTOR_PASSWORD", "UNLOCK_PASSWORD") and not os.getenv(key):
                    db.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(role)))
                    continue
                password = os.environ[key]
                if not password:
                    raise ValueError("Empty role password")
                db.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)))
            db.execute("GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA workflow "
                       "TO agent_worker")


if __name__ == "__main__":
    setup()
