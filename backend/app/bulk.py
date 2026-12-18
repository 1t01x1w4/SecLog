"""Defer secondary index writes only on empty tables in an explicit write transaction."""

from contextlib import contextmanager

MIN_BYTES = 2 * 1024**2
# Only exact, application-owned definitions are eligible. No SQL from the database
# is executed. Leave unique constraints, foreign keys and custom indexes intact.
DEFINITIONS = {
    "events": {
        "events_time": "(source,occurred_at_utc,source_event_id)",
        "auth_host": "(kind,host,occurred_at_utc) WHERE kind='linux'",
        "windows_lookup": "(source,event_code,host,occurred_at_utc) WHERE event_code IS NOT NULL",
        "event_request": "(source,request_id) WHERE request_id<>''",
        "peer_time": "(source,peer_ip,kind,occurred_at_utc,id)",
        "audit_address": "(source,observed_ip,occurred_at_utc) WHERE kind='audit'",
        "detection_order": "(source,detector,rule_group,occurred_at_utc,source_event_id)",
    },
    "gateway": {
        "gateway_time": "(source,occurred_at_utc,id)",
        "gateway_request": "(source,request_id,occurred_at_utc,id) WHERE request_id<>''",
        "gateway_route": "(source,observed_ip,action,object_id,occurred_at_utc,id)",
    },
}


@contextmanager
def deferred_indexes(db, table, size):
    pending = []
    definitions = DEFINITIONS[table]
    if size >= MIN_BYTES and not db.run(f"SELECT 1 FROM {table} LIMIT 1").first():
        existing = dict(
            db.run(
                "SELECT name,sql FROM sqlite_master WHERE type='index' AND tbl_name=?",
                (table,),
            ).all()
        )
        for name, definition in definitions.items():
            statement = f"CREATE INDEX {name} ON {table}{definition}"
            if existing.get(name) == statement:
                db.run(f"DROP INDEX {name}")
                pending.append(statement)
    yield
    # On failure the surrounding transaction rolls back both data and DDL.
    for statement in pending:
        db.run(statement)
