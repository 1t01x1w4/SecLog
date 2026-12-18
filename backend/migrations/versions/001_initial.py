from alembic import op

revision = "001"
down_revision = None

SCHEMA = """
CREATE TABLE imports (
 id INTEGER PRIMARY KEY, source TEXT NOT NULL, timezone TEXT NOT NULL,
 sha256 TEXT NOT NULL, received_at TEXT NOT NULL, filename TEXT NOT NULL,
 added INTEGER DEFAULT 0, duplicates INTEGER DEFAULT 0, rejected INTEGER DEFAULT 0,
 conflicts INTEGER DEFAULT 0, analyzed INTEGER DEFAULT 0
);
CREATE TABLE events (
 id INTEGER PRIMARY KEY, source TEXT NOT NULL, source_event_id TEXT NOT NULL,
 observed_local TEXT NOT NULL, occurred_at_utc TEXT NOT NULL, actor_id TEXT NOT NULL,
 observed_ip TEXT NOT NULL, action TEXT NOT NULL, outcome TEXT NOT NULL,
 raw_action TEXT NOT NULL, raw_result TEXT NOT NULL, object_id TEXT NOT NULL,
 content_hash TEXT NOT NULL, UNIQUE(source,source_event_id)
);
CREATE INDEX events_time ON events(source,occurred_at_utc,source_event_id);
CREATE TABLE import_rows (
 import_id INTEGER REFERENCES imports, row_no INTEGER NOT NULL,
 event_id INTEGER REFERENCES events, status TEXT NOT NULL, reason TEXT NOT NULL,
 PRIMARY KEY(import_id,row_no)
);
CREATE INDEX provenance ON import_rows(event_id);
CREATE TABLE alerts(
 id INTEGER PRIMARY KEY, source TEXT NOT NULL, rule TEXT NOT NULL, version TEXT NOT NULL,
 group_key TEXT NOT NULL, start_at TEXT NOT NULL, end_at TEXT NOT NULL,
 trigger_id TEXT NOT NULL, triggered_at TEXT NOT NULL, severity TEXT NOT NULL,
 fingerprint TEXT NOT NULL, snapshot TEXT NOT NULL, current INTEGER DEFAULT 1,
 status TEXT DEFAULT '待研判', UNIQUE(fingerprint,snapshot)
);
CREATE TABLE alert_events(
 alert_id INTEGER REFERENCES alerts, event_id INTEGER REFERENCES events,
 role TEXT NOT NULL, PRIMARY KEY(alert_id,event_id)
);
CREATE TABLE reviews(
 id INTEGER PRIMARY KEY, alert_id INTEGER REFERENCES alerts, status TEXT NOT NULL,
 author TEXT NOT NULL, recorded_at TEXT NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE cases(
 id INTEGER PRIMARY KEY,title TEXT NOT NULL,owner TEXT NOT NULL,status TEXT DEFAULT '调查中',
 source TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE case_alerts(
 case_id INTEGER REFERENCES cases, alert_id INTEGER UNIQUE REFERENCES alerts,
 PRIMARY KEY(case_id,alert_id)
);
CREATE TABLE case_entries(
 id INTEGER PRIMARY KEY,case_id INTEGER REFERENCES cases,kind TEXT NOT NULL,
 author TEXT NOT NULL,recorded_at TEXT NOT NULL,content TEXT NOT NULL,
 event_id INTEGER REFERENCES events, task TEXT
);
CREATE INDEX case_history ON case_entries(case_id,id)
"""


def upgrade():
    for statement in SCHEMA.split(";"):
        op.execute(statement)
