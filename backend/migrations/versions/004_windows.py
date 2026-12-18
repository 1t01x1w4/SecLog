"""Windows logon metadata and versioned cross-source leads."""

from alembic import op

revision = "004"
down_revision = "003"


def upgrade():
    op.execute("ALTER TABLE events ADD COLUMN event_code INTEGER")
    op.execute("ALTER TABLE events ADD COLUMN record_id TEXT")
    op.execute("ALTER TABLE events ADD COLUMN logon_type INTEGER")
    op.execute("ALTER TABLE events ADD COLUMN account_domain TEXT")
    op.execute("ALTER TABLE events ADD COLUMN failure_status TEXT")
    op.execute("ALTER TABLE events ADD COLUMN peers TEXT")
    op.execute("ALTER TABLE alert_events ADD COLUMN peers TEXT")
    op.execute(
        "CREATE INDEX windows_lookup ON events(source,event_code,host,occurred_at_utc)"
    )
