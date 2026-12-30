"""Fixed-width UTC decision times and durable dependency reservations."""
from alembic import op

revision = "0009_safety"
down_revision = "0008_executor"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE execution.runs ADD dependencies text[] NOT NULL DEFAULT '{}';
        UPDATE execution.runs SET dependencies=ARRAY['database','payment']
          WHERE service='api' AND phase IN ('intent','verifying','unclear');
        CREATE OR REPLACE FUNCTION audit_approval() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
        BEGIN
          INSERT INTO public.audit_events(alert_id,incident_id,event_type,details)
          SELECT id, incident_id, 'approval_decided', jsonb_build_object(
            'revision', NEW.revision, 'proposal_id', NEW.proposal_id, 'decision', NEW.decision,
            'reviewer', session_user, 'actor', NEW.actor, 'source', NEW.source,
            'decided_at', to_char(NEW.created_at AT TIME ZONE 'UTC',
                                  'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"'))
          FROM public.alerts WHERE incident_id=NEW.incident_id ORDER BY id LIMIT 1;
          RETURN NEW;
        END $$;
    """)


def downgrade() -> None:
    raise RuntimeError("Cannot discard active dependency reservations")
