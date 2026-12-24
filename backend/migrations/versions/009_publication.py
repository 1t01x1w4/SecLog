"""Recoverable chunked publication, one active writer per instance."""

from alembic import op

revision = "009"
down_revision = "008"


def upgrade():
    op.execute(
        "ALTER TABLE analysis_state ADD COLUMN generation INTEGER REFERENCES jobs(id)"
    )
    op.execute("""CREATE TABLE publication(
        slot INTEGER PRIMARY KEY CHECK(slot=1), generation INTEGER NOT NULL REFERENCES jobs(id),
        source TEXT NOT NULL, base INTEGER NOT NULL, published INTEGER NOT NULL DEFAULT 0)""")
    op.execute(
        "CREATE TABLE previous_events(id INTEGER PRIMARY KEY,correlation TEXT,peers TEXT)"
    )
    op.execute(
        "CREATE TABLE previous_alerts(id INTEGER PRIMARY KEY,was_current INTEGER NOT NULL)"
    )
    op.execute("""CREATE VIEW prior_alerts AS
        SELECT a.id,a.source,a.rule,a.version,a.group_key,a.start_at,a.end_at,a.trigger_id,
        a.triggered_at,a.severity,a.fingerprint,a.snapshot,coalesce(p.was_current,a.current) AS current,a.status
        FROM alerts a LEFT JOIN previous_alerts p ON p.id=a.id
        WHERE a.id <= (SELECT base FROM publication WHERE slot=1)""")
