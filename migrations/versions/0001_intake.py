"""Initial alert intake and runtime privileges."""
from alembic import op

revision = "0001"
down_revision = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE incidents (
            id serial PRIMARY KEY,
            status varchar NOT NULL CHECK (status IN ('open','resolved')),
            severity varchar NOT NULL,
            opened_at timestamptz NOT NULL DEFAULT now(),
            resolved_at timestamptz
        );
        CREATE TABLE alerts (
            id serial PRIMARY KEY,
            incident_id integer UNIQUE REFERENCES incidents,
            fingerprint varchar NOT NULL,
            starts_at timestamptz NOT NULL,
            ends_at timestamptz,
            status varchar NOT NULL CHECK (status IN ('firing','resolved')),
            raw_payload jsonb NOT NULL,
            delivery_count integer NOT NULL DEFAULT 1,
            UNIQUE (fingerprint, starts_at)
        );
        CREATE TABLE jobs (
            id serial PRIMARY KEY,
            incident_id integer NOT NULL UNIQUE REFERENCES incidents,
            status varchar NOT NULL CHECK (status IN ('pending','cancelled')),
            attempts integer NOT NULL DEFAULT 0,
            created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE TABLE audit_events (
            id serial PRIMARY KEY,
            alert_id integer NOT NULL REFERENCES alerts,
            incident_id integer REFERENCES incidents,
            event_type varchar NOT NULL,
            details jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        );
        GRANT SELECT, INSERT, UPDATE ON incidents, alerts TO intake;
        GRANT SELECT, INSERT, UPDATE (status) ON jobs TO intake;
        GRANT INSERT, SELECT (id) ON audit_events TO intake;
        GRANT USAGE ON SEQUENCE incidents_id_seq, alerts_id_seq,
            jobs_id_seq, audit_events_id_seq TO intake;
    """)


def downgrade() -> None:
    for table in ("audit_events", "jobs", "alerts", "incidents"):
        op.drop_table(table)
