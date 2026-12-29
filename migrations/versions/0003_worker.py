"""Durable workflow ownership, decisions and outcomes."""
from alembic import op

revision = "0003_worker"
down_revision = "0002_service_grouping"


def upgrade() -> None:
    op.execute("""
        DO $$ BEGIN
          IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='agent_worker') THEN
            CREATE ROLE agent_worker;
          END IF;
          IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='agent_reviewer') THEN
            CREATE ROLE agent_reviewer;
          END IF;
        END $$;
        ALTER TABLE jobs DROP CONSTRAINT jobs_status_check,
          ADD CONSTRAINT jobs_status_check CHECK (status IN
            ('pending','cancelled','running','waiting_approval','completed','escalated')),
          ADD revision integer NOT NULL DEFAULT 1,
          ADD proposal_version integer,
          ADD steps integer NOT NULL DEFAULT 0,
          ADD worker_id varchar, ADD claim_token varchar,
          ADD lease_until timestamptz, ADD heartbeat_at timestamptz,
          ADD completed_at timestamptz, ADD last_error varchar, ADD outcome varchar,
          ADD executed_version integer;
        CREATE INDEX ix_jobs_claim ON jobs(status,lease_until,id);
        CREATE UNIQUE INDEX uq_simulated_execution ON audit_events(incident_id)
          WHERE event_type='simulated_execution';
        CREATE TABLE approvals (
          incident_id integer REFERENCES incidents, revision integer,
          decision varchar NOT NULL CHECK(decision IN ('approve','reject')),
          created_at timestamptz NOT NULL DEFAULT now(),
          PRIMARY KEY(incident_id,revision)
        );
        REVOKE INSERT, UPDATE(status) ON jobs FROM intake;
        GRANT INSERT(incident_id,status), UPDATE(revision) ON jobs TO intake;
        GRANT SELECT ON jobs, incidents, alerts, approvals TO agent_worker;
        GRANT UPDATE ON jobs TO agent_worker;
        GRANT SELECT ON jobs, approvals TO agent_reviewer;
        GRANT INSERT(incident_id,revision,decision) ON approvals TO agent_reviewer;
        GRANT INSERT ON audit_events TO agent_worker;
        GRANT USAGE ON SEQUENCE audit_events_id_seq TO agent_worker;
        CREATE SCHEMA workflow;
        GRANT USAGE ON SCHEMA workflow TO agent_worker;
        CREATE FUNCTION record_approval() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
        BEGIN
          PERFORM 1 FROM public.jobs WHERE incident_id=NEW.incident_id
            AND status='waiting_approval' AND revision=NEW.revision
            AND proposal_version=NEW.revision FOR UPDATE;
          IF NOT FOUND THEN RETURN NULL; END IF;
          RETURN NEW;
        END $$;
        CREATE TRIGGER current_proposal BEFORE INSERT ON approvals
          FOR EACH ROW EXECUTE FUNCTION record_approval();
        CREATE FUNCTION audit_approval() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
        BEGIN
          INSERT INTO public.audit_events(alert_id, incident_id, event_type, details)
          SELECT id, incident_id, 'approval_decided',
            jsonb_build_object('revision', NEW.revision, 'decision', NEW.decision,
                               'reviewer', session_user)
          FROM public.alerts WHERE incident_id=NEW.incident_id ORDER BY id LIMIT 1;
          RETURN NEW;
        END $$;
        CREATE TRIGGER audit_decision AFTER INSERT ON approvals
          FOR EACH ROW EXECUTE FUNCTION audit_approval();
    """)


def downgrade() -> None:
    raise RuntimeError("Downgrade would discard workflow history and approvals")
