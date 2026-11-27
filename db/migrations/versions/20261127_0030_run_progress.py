"""Run progress: the stages of a run, written as they are reached.

A run's result is stored once, at its end. These rows say what the run is doing until then, for
the run page: the stage, the part of the system that did the work, and a few facts (counts, file
names, outcomes, durations). Intelligence (knowledge schema) writes them, one short transaction
per stage; the API only reads them. They are not part of a result and nothing is decided from
them. ``attempt`` is the worker's attempt at the run (a run is tried again after a crash), ``seq``
the order within it.

No source code, no diff and no model text is stored here; the size check keeps a row small.

Revision ID: 20261127_0030
Revises: 20261127_0029
"""

from alembic import op

revision = "20261127_0030"
down_revision = "20261127_0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE knowledge.run_progress (
            run_id uuid NOT NULL,
            attempt integer NOT NULL CHECK (attempt >= 1),
            seq integer NOT NULL CHECK (seq >= 1),
            stage text NOT NULL CHECK (stage ~ '^[a-z_]{1,48}$'),
            component text NOT NULL CHECK (component IN (
                'api', 'pubsub', 'intelligence', 'database', 'model', 'sandbox',
                'developer_machine')),
            status text NOT NULL CHECK (status IN ('started', 'done', 'failed')),
            at timestamptz NOT NULL DEFAULT now(),
            payload jsonb NOT NULL DEFAULT '{}'::jsonb
                CHECK (jsonb_typeof(payload) = 'object' AND pg_column_size(payload) < 8192),
            PRIMARY KEY (run_id, attempt, seq)
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE knowledge.run_progress")
