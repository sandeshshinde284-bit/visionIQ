"""Learn from outcomes: how each pull request VisionIQ opened ended.

Azure DevOps reports a pull request's status on the same "pull request updated" delivery the API
already handles for new commits. The API records the end here: completed (merged) or abandoned,
when, and the head commit at that moment. A closing head other than verified_head_sha means people
changed the fix before it was merged. Only people complete or abandon a pull request (HG-01); this
records what they decided, it never decides.

Revision ID: 20261126_0028
Revises: 20261116_0027

Three nullable columns on workflow.fix_pull_requests: no rewrite of existing rows, no permission
change (the API already updates this table and Intelligence reads the workflow schema).
"""

from alembic import op

revision = "20261126_0028"
down_revision = "20261116_0027"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE workflow.fix_pull_requests
            ADD COLUMN outcome text NULL CHECK (outcome IN ('completed', 'abandoned')),
            ADD COLUMN closed_at timestamptz NULL,
            ADD COLUMN closed_head_sha text NULL CHECK (closed_head_sha ~ '^[0-9a-f]{40,64}$'),
            -- Not "..._outcome_check": PostgreSQL already gives that name to the column check on
            -- outcome above, and the first deploy failed on the duplicate name.
            ADD CONSTRAINT fix_pull_requests_outcome_complete
                CHECK ((outcome IS NULL) = (closed_at IS NULL)
                       AND (outcome IS NULL) = (closed_head_sha IS NULL))
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE workflow.fix_pull_requests
            DROP CONSTRAINT fix_pull_requests_outcome_complete,
            DROP COLUMN closed_head_sha,
            DROP COLUMN closed_at,
            DROP COLUMN outcome
        """
    )
