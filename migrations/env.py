from alembic import context

from agent.core.config import Settings
from agent.db.models import Base
from agent.db.session import database

with database(Settings()).connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
