"""Bind the displayed simulation to the published revision."""
from alembic import op

revision = "0005_proposal_action"
down_revision = "0004_review_window"


def upgrade() -> None:
    op.execute("""
        ALTER TABLE jobs ADD proposal_action varchar
          CHECK (proposal_action IN ('simulate_restart','simulate_rollback'));
        UPDATE jobs SET proposal_action='simulate_restart' WHERE proposal_version IS NOT NULL;
    """)


def downgrade() -> None:
    raise RuntimeError("Cannot discard the action bound to an approval")
