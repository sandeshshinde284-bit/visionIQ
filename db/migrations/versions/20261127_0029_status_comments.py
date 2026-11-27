"""Status comment: one VisionIQ comment per pickup that says where the ticket's analysis is.

The API (workflow schema) owns it. The row is keyed on the brief run that the pickup created; the
fix run that follows the brief is found through the run table, so the same comment carries the
whole journey (started, brief posted, fix running, pull request or none). ``published_stage`` is
what the comment on the ticket says now; a worker compares it with the stage the workflow tables
show and updates the comment when they differ.

Revision ID: 20261127_0029
Revises: 20261126_0028
"""

from alembic import op

revision = "20261127_0029"
down_revision = "20261126_0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE workflow.status_comments (
            run_id uuid PRIMARY KEY REFERENCES workflow.analysis_runs (run_id),
            -- 'record' keeps what would have been sent here and calls nothing external.
            mode text NULL CHECK (mode IN ('record', 'ado')),
            comment_id text NULL CHECK (length(comment_id) BETWEEN 1 AND 200),
            -- The stage the comment shows, e.g. 'started' or 'pull_request:38805'.
            published_stage text NULL
                CHECK (published_stage ~ '^[a-z_]{1,32}(:[0-9A-Za-z_.-]{1,100})?$'),
            comment_body text NULL,
            reason text NULL CHECK (reason ~ '^[A-Za-z_0-9]{1,64}$'),
            attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
            -- Also the lease: a worker that takes the row moves this into the future.
            available_at timestamptz NOT NULL DEFAULT now(),
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    raise RuntimeError("Status comment records are delivery history; use a forward migration.")
