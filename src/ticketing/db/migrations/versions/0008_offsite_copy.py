"""When the backups were last sent away from the machine

A backup on the database's own disk is lost with it. That sending it away had stopped showed
nowhere. scripts/backup.sh writes the time down here, and an alert looks at its age.
"""

from alembic import op

from ticketing.db.migrations import run_script

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_script(
        """
        CREATE TABLE offsite_copy (
            only_row boolean PRIMARY KEY DEFAULT true
                CONSTRAINT offsite_copy_only_row CHECK (only_row),
            sent_at timestamptz NOT NULL
        );
        GRANT SELECT ON offsite_copy TO ticketing_worker;
        """
    )


def downgrade() -> None:
    op.drop_table("offsite_copy")
