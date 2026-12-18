"""Per-source cursors and indexes for bounded, late-arrival-aware analysis."""

from alembic import op

revision = "005"
down_revision = "004"


def upgrade():
    op.execute("""CREATE TABLE analysis_state(
        source TEXT PRIMARY KEY, revision TEXT NOT NULL, event_id INTEGER NOT NULL,
        gateway_id INTEGER NOT NULL, summary TEXT NOT NULL)""")
    # NULL detector identifies legacy events until their first analysis.
    for column in ("detector", "rule_group", "peer_ip"):
        op.execute(f"ALTER TABLE events ADD COLUMN {column} TEXT")
    op.execute("CREATE INDEX event_cursor ON events(source,id)")
    op.execute("CREATE INDEX gateway_cursor ON gateway(source,id)")
    op.execute(
        "CREATE INDEX event_request ON events(source,request_id) WHERE request_id<>''"
    )
    op.execute(
        "CREATE INDEX gateway_request ON gateway(source,request_id,occurred_at_utc,id) WHERE request_id<>''"
    )
    op.execute(
        "CREATE INDEX gateway_route ON gateway(source,observed_ip,action,object_id,occurred_at_utc,id)"
    )
    op.execute(
        "CREATE INDEX peer_time ON events(source,peer_ip,kind,occurred_at_utc,id)"
    )
    op.execute(
        "CREATE INDEX audit_address ON events(source,observed_ip,occurred_at_utc) WHERE kind='audit'"
    )
    op.execute(
        "CREATE INDEX detection_order ON events(source,detector,rule_group,occurred_at_utc,source_event_id)"
    )
    op.execute(
        "CREATE INDEX active_groups ON alerts(source,rule,group_key) WHERE current=1"
    )
    op.execute("CREATE INDEX pending_batches ON imports(source,analyzed)")
