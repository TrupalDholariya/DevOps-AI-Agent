"""Publish the validated target, evidence and escalation reason with the job."""
from alembic import op

revision = "0006_policy"
down_revision = "0005_proposal_action"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE jobs ADD diagnosis_review jsonb;
        REVOKE SELECT ON jobs FROM intake;
        GRANT SELECT (id, incident_id, status, attempts, revision, proposal_version,
                      proposal_action, steps, worker_id, claim_token, lease_until, heartbeat_at,
                      last_error, outcome, executed_version, created_at, completed_at) ON jobs TO intake;
    """)


def downgrade() -> None:
    raise RuntimeError("Cannot discard proposal evidence and target bindings")
