"""Bind a decision to the published review and make execution single-use."""
from alembic import op

revision = "0007_human_review"
down_revision = "0006_policy"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE jobs ADD proposal_display jsonb, ADD proposal_expires_at timestamptz;
        ALTER TABLE approvals ADD proposal_id varchar, ADD actor varchar, ADD source varchar,
          ADD consumed_at timestamptz;
        ALTER TABLE approvals ADD CONSTRAINT approval_source
          CHECK(source IN ('page','api','cli'));
        GRANT INSERT(proposal_id,actor,source) ON approvals TO agent_reviewer;
        GRANT UPDATE(consumed_at) ON approvals TO agent_worker;

        CREATE FUNCTION review_proposal_id(j public.jobs) RETURNS text
        LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp AS $$
          SELECT CASE WHEN j.proposal_display IS NOT NULL AND j.proposal_expires_at IS NOT NULL
            THEN encode(sha256(convert_to(jsonb_build_array(j.incident_id, j.proposal_version,
              j.proposal_action, j.diagnosis_review, j.proposal_display,
              extract(epoch FROM j.proposal_expires_at))::text,'UTF8')),'hex') END
        $$;

        CREATE OR REPLACE FUNCTION record_approval() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
        DECLARE job public.jobs;
        BEGIN
          SELECT * INTO job FROM public.jobs WHERE incident_id=NEW.incident_id FOR UPDATE;
          IF NOT FOUND OR job.status NOT IN ('running','waiting_approval')
            OR job.revision IS DISTINCT FROM NEW.revision
            OR job.proposal_version IS DISTINCT FROM NEW.revision
            OR job.executed_version IS NOT NULL OR job.proposal_expires_at IS NULL
            OR job.proposal_action IS NULL OR job.proposal_action NOT IN ('simulate_restart','simulate_rollback')
            OR NEW.proposal_id IS NULL OR NEW.proposal_id IS DISTINCT FROM public.review_proposal_id(job)
            OR NEW.actor IS NULL OR NEW.actor !~ '^[A-Za-z0-9_.@-]{1,64}$'
            OR NEW.source IS NULL OR NEW.source NOT IN ('page','api','cli')
            OR NOT EXISTS (SELECT FROM public.incidents WHERE id=NEW.incident_id AND status='open')
          THEN RETURN NULL; END IF;
          NEW.created_at := clock_timestamp();
          IF NEW.created_at >= job.proposal_expires_at THEN RETURN NULL; END IF;
          RETURN NEW;
        END $$;

        CREATE OR REPLACE FUNCTION audit_approval() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
        BEGIN
          INSERT INTO public.audit_events(alert_id,incident_id,event_type,details)
          SELECT id, incident_id, 'approval_decided', jsonb_build_object(
            'revision', NEW.revision, 'proposal_id', NEW.proposal_id, 'decision', NEW.decision,
            'reviewer', session_user, 'actor', NEW.actor, 'source', NEW.source,
            'decided_at', NEW.created_at)
          FROM public.alerts WHERE incident_id=NEW.incident_id ORDER BY id LIMIT 1;
          RETURN NEW;
        END $$;
    """)


def downgrade() -> None:
    raise RuntimeError("Cannot discard bound reviewer decisions or consumption history")
