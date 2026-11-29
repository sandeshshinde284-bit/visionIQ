"""The branch a run works against, resolved at pickup; null for older runs.

Revision ID: 20261129_0031
Revises: 20261127_0030
"""

from alembic import op

revision = "20261129_0031"
down_revision = "20261127_0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
        ALTER TABLE workflow.analysis_runs
            ADD COLUMN target_branch text
                CHECK (target_branch ~ '^[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}$'
                       AND position('..' IN target_branch) = 0)
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE workflow.analysis_runs DROP COLUMN target_branch")
