"""Allow exact-version decisions while the worker checkpoints the interrupt."""
from alembic import op

revision = "0004_review_window"
down_revision = "0003_worker"


def _install(statuses: str) -> None:
    op.execute(f"""
        CREATE OR REPLACE FUNCTION record_approval() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
        BEGIN
          PERFORM 1 FROM public.jobs WHERE incident_id=NEW.incident_id
            AND status IN ({statuses}) AND revision=NEW.revision
            AND proposal_version=NEW.revision FOR UPDATE;
          IF NOT FOUND THEN RETURN NULL; END IF;
          RETURN NEW;
        END $$;
    """)


def upgrade() -> None:
    _install("'running','waiting_approval'")


def downgrade() -> None:
    _install("'waiting_approval'")
