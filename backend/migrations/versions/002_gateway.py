"""新增网关证据，不改写已有审计事件、告警或案件。"""

from alembic import op

revision = "002"
down_revision = "001"


def upgrade():
    op.execute("ALTER TABLE imports ADD COLUMN kind TEXT NOT NULL DEFAULT 'audit'")
    op.execute("ALTER TABLE events ADD COLUMN request_id TEXT NOT NULL DEFAULT ''")
    op.execute("ALTER TABLE events ADD COLUMN correlation TEXT")
    op.execute("ALTER TABLE alert_events ADD COLUMN correlation TEXT")
    op.execute("""CREATE TABLE gateway (
        id INTEGER PRIMARY KEY, source TEXT NOT NULL, identity TEXT NOT NULL,
        import_id INTEGER NOT NULL REFERENCES imports, row_no INTEGER NOT NULL,
        occurred_at_utc TEXT NOT NULL, observed_ip TEXT NOT NULL,
        method TEXT NOT NULL, action TEXT NOT NULL, object_id TEXT NOT NULL,
        request_id TEXT NOT NULL, status INTEGER NOT NULL, body_bytes_sent INTEGER NOT NULL,
        UNIQUE(source,identity)
    )""")
    op.execute(
        "ALTER TABLE import_rows ADD COLUMN gateway_id INTEGER REFERENCES gateway"
    )
    op.execute("CREATE INDEX gateway_time ON gateway(source,occurred_at_utc,id)")
    op.execute("CREATE INDEX gateway_refs ON import_rows(gateway_id)")
