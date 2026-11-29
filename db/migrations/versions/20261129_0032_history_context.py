"""Immutable historical execution context; existing runs retain normal behaviour.

Revision ID: 20261129_0032
Revises: 20261129_0031
"""

from alembic import op

revision = "20261129_0032"
down_revision = "20261129_0031"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE workflow.analysis_runs
            ADD COLUMN history_cutoff timestamptz,
            ADD COLUMN parent_brief_run_id uuid,
            ADD CONSTRAINT analysis_runs_history_parent
                CHECK (parent_brief_run_id IS NULL OR history_cutoff IS NOT NULL)
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE workflow.analysis_runs
            DROP CONSTRAINT analysis_runs_history_parent,
            DROP COLUMN parent_brief_run_id,
            DROP COLUMN history_cutoff
        """
    )
