"""Run as migration owner inside a rolled-back schema on the test server."""
from importlib import import_module

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text

from agent.core.config import Settings
from agent.db.session import database


def test_service_migration() -> None:
    settings = Settings()
    assert (settings.db_host, settings.db_name) == ("test-db", "agent_test")
    initial = import_module("migrations.versions.0001_intake")
    grouping = import_module("migrations.versions.0002_service_grouping")
    with database(settings).connect() as db:
        db.execute(text("CREATE SCHEMA migration_check"))
        db.execute(text("SET LOCAL search_path TO migration_check"))
        with Operations.context(MigrationContext.configure(db)):
            initial.upgrade()
            db.exec_driver_sql("""
                INSERT INTO incidents(status,severity) VALUES ('open','high'),('open','high');
                INSERT INTO jobs(incident_id,status) VALUES (1,'pending'),(2,'pending');
                INSERT INTO alerts(incident_id,fingerprint,starts_at,status,raw_payload)
                VALUES (1,'a',now(),'firing','{"labels":{"instance":"api:8000","route":"/checkout"}}'),
                       (2,'b',now(),'firing','{"labels":{"instance":"payment:8000","route":"/pay"}}');
                INSERT INTO audit_events(alert_id,incident_id,event_type,details)
                VALUES (1,1,'incident_opened','{}')
            """)
            with pytest.raises(RuntimeError, match="Multiple open"), db.begin_nested():
                grouping.upgrade()
            db.execute(text("UPDATE incidents SET status='resolved' WHERE id=1"))
            db.execute(text("UPDATE alerts SET status='resolved' WHERE id=1"))
            db.execute(text("UPDATE jobs SET status='cancelled' WHERE id=1"))
            grouping.upgrade()
            assert db.execute(text("""
                SELECT i.id, service, j.id FROM incidents i JOIN jobs j
                ON i.id=j.incident_id ORDER BY i.id
            """)).all() == [(1, "payment", 1), (2, "payment", 2)]
            assert db.scalar(text("SELECT incident_id FROM audit_events")) == 1
            grouping.downgrade()
            grouping.upgrade()
            db.exec_driver_sql("""
                INSERT INTO alerts(incident_id,fingerprint,starts_at,status,raw_payload)
                VALUES (2,'c',now(),'firing','{}')
            """)
            with pytest.raises(RuntimeError, match="Cannot downgrade"):
                grouping.downgrade()
        db.rollback()
