"""Separate approval, worker and execution privileges."""
from alembic import op

revision = "0008_executor"
down_revision = "0007_human_review"


def upgrade() -> None:
    op.execute("""
        CREATE ROLE agent_executor;
        CREATE ROLE agent_unlock;
        CREATE SCHEMA execution;
        GRANT USAGE ON SCHEMA execution TO agent_executor,agent_unlock;
        REVOKE UPDATE(consumed_at) ON approvals FROM agent_worker;
        ALTER TABLE jobs DROP CONSTRAINT jobs_proposal_action_check,
          ADD CHECK (proposal_action IN ('simulate_restart','simulate_rollback','real_restart')),
          DROP CONSTRAINT jobs_status_check,
          ADD CHECK (status IN ('pending','cancelled','running','waiting_approval',
                                'awaiting_executor','completed','escalated'));

        CREATE OR REPLACE FUNCTION record_approval() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
        DECLARE job public.jobs;
        BEGIN
          SELECT * INTO job FROM public.jobs WHERE incident_id=NEW.incident_id FOR UPDATE;
          IF NOT FOUND OR job.status NOT IN ('running','waiting_approval')
            OR job.revision IS DISTINCT FROM NEW.revision
            OR job.proposal_version IS DISTINCT FROM NEW.revision
            OR job.executed_version IS NOT NULL OR job.proposal_expires_at IS NULL
            OR job.proposal_action IS NULL OR job.proposal_action NOT IN
              ('simulate_restart','simulate_rollback','real_restart')
            OR NEW.proposal_id IS NULL OR NEW.proposal_id IS DISTINCT FROM public.review_proposal_id(job)
            OR NEW.actor IS NULL OR NEW.actor !~ '^[A-Za-z0-9_.@-]{1,64}$'
            OR NEW.source IS NULL OR NEW.source NOT IN ('page','api','cli')
            OR NOT EXISTS (SELECT FROM public.incidents WHERE id=NEW.incident_id AND status='open')
          THEN RETURN NULL; END IF;
          NEW.created_at := clock_timestamp();
          IF NEW.created_at >= job.proposal_expires_at THEN RETURN NULL; END IF;
          RETURN NEW;
        END $$;

        CREATE FUNCTION execution.simulated() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
        BEGIN
          UPDATE public.approvals SET consumed_at=clock_timestamp()
          WHERE incident_id=NEW.incident_id AND revision=NEW.revision
            AND NEW.executed_version=NEW.revision AND NEW.proposal_version=NEW.revision
            AND proposal_id=public.review_proposal_id(NEW) AND decision='approve'
            AND consumed_at IS NULL AND clock_timestamp()<NEW.proposal_expires_at;
          IF NOT FOUND THEN RAISE EXCEPTION 'Invalid simulation approval'; END IF;
          RETURN NEW;
        END $$;
        CREATE TRIGGER simulation_consumed AFTER UPDATE OF executed_version ON jobs
          FOR EACH ROW WHEN (NEW.executed_version IS NOT NULL AND OLD.executed_version IS NULL
            AND NEW.proposal_action IN ('simulate_restart','simulate_rollback'))
          EXECUTE FUNCTION execution.simulated();

        CREATE TABLE execution.runs (
          incident_id integer PRIMARY KEY REFERENCES public.incidents,
          revision integer NOT NULL, proposal_id text UNIQUE NOT NULL,
          service text NOT NULL CHECK(service IN ('database','api','payment')),
          before_state jsonb NOT NULL, phase text NOT NULL DEFAULT 'intent'
            CHECK(phase IN ('intent','verifying','unclear','verified','failed','released')),
          started timestamptz NOT NULL DEFAULT clock_timestamp(),
          result jsonb, updated timestamptz NOT NULL DEFAULT clock_timestamp()
        );
        CREATE UNIQUE INDEX active_service ON execution.runs(service)
          WHERE phase IN ('intent','verifying','unclear');
        GRANT SELECT,INSERT,UPDATE(phase,result,updated) ON execution.runs TO agent_executor;
        GRANT SELECT ON execution.runs TO agent_unlock;
        GRANT SELECT ON jobs,incidents,alerts,approvals TO agent_executor;
        GRANT UPDATE(status,outcome,executed_version,completed_at) ON jobs TO agent_executor;
        GRANT UPDATE(consumed_at) ON approvals TO agent_executor;
        GRANT INSERT ON audit_events TO agent_executor;
        GRANT USAGE ON SEQUENCE audit_events_id_seq TO agent_executor;

        CREATE FUNCTION execution.release_lock(i integer, who text, observed jsonb) RETURNS void
        LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,public,pg_temp AS $$
        BEGIN
          IF who IS NULL OR who !~ '^[A-Za-z0-9_.@-]{1,64}$' OR observed IS NULL
             OR NOT pg_try_advisory_xact_lock(9,i) THEN RAISE EXCEPTION 'Invalid release'; END IF;
          UPDATE execution.runs SET phase='released',updated=clock_timestamp()
            WHERE incident_id=i AND phase='unclear' AND service=observed->>'service';
          IF NOT FOUND THEN RAISE EXCEPTION 'No unclear run'; END IF;
          INSERT INTO public.audit_events(alert_id,incident_id,event_type,details)
          SELECT id,i,'execution_released',jsonb_build_object(
            'actor',who,'role',session_user,'state',observed)
          FROM public.alerts WHERE incident_id=i ORDER BY id LIMIT 1;
        END $$;
        REVOKE ALL ON FUNCTION execution.release_lock(integer,text,jsonb) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION execution.release_lock(integer,text,jsonb) TO agent_unlock;
    """)


def downgrade() -> None:
    raise RuntimeError("Cannot discard execution history")
