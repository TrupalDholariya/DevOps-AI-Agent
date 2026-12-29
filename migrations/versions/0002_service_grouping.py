"""Allow multiple alert occurrences per incident and one open incident per service."""
import sqlalchemy as sa
from alembic import op

revision = "0002_service_grouping"
down_revision = "0001"


def upgrade() -> None:
    op.add_column("incidents", sa.Column("service", sa.String()))
    # Freeze the original classification here so future rules cannot change this migration.
    op.execute("""
        UPDATE incidents i SET service = CASE
            WHEN a.raw_payload #>> '{labels,alertname}' = 'DatabaseConnectionFailure'
                THEN 'database'
            WHEN a.raw_payload #>> '{labels,instance}' = 'payment:8000'
                THEN 'payment'
            WHEN a.raw_payload #>> '{labels,instance}' = 'api:8000'
                THEN CASE WHEN a.raw_payload #>> '{labels,route}' = '/checkout'
                          THEN 'payment' ELSE 'api' END
            ELSE coalesce('instance:' || nullif(a.raw_payload #>> '{labels,instance}', ''),
                          'unknown:' || a.fingerprint)
        END FROM alerts a WHERE a.incident_id = i.id
    """)
    db = op.get_bind()
    if db.scalar(sa.text("SELECT EXISTS (SELECT FROM incidents WHERE service IS NULL)")):
        raise RuntimeError("Cannot classify an incident without an alert")
    if db.scalar(sa.text("""
        SELECT EXISTS (SELECT FROM incidents WHERE status='open'
                       GROUP BY service HAVING count(*) > 1)
    """)):
        raise RuntimeError("Multiple open incidents for one service require review")
    op.alter_column("incidents", "service", nullable=False)
    op.create_index("uq_open_incident_per_service", "incidents", ["service"],
                    unique=True, postgresql_where=sa.text("status = 'open'"))
    op.drop_constraint("alerts_incident_id_key", "alerts", type_="unique")
    op.create_index("ix_alerts_incident_status", "alerts", ["incident_id", "status"])


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("""
        SELECT EXISTS (SELECT FROM alerts WHERE incident_id IS NOT NULL
                       GROUP BY incident_id HAVING count(*) > 1)
    """)):
        raise RuntimeError("Cannot downgrade incidents with multiple alerts")
    op.create_unique_constraint("alerts_incident_id_key", "alerts", ["incident_id"])
    op.drop_index("ix_alerts_incident_status", table_name="alerts")
    op.drop_index("uq_open_incident_per_service", table_name="incidents")
    op.drop_column("incidents", "service")
