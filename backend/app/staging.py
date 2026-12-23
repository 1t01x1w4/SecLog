"""Compute against a WAL snapshot. Only publish a still-current result."""

from contextlib import contextmanager

from .db import unit

ALERT_FIELDS = "source,rule,version,group_key,start_at,end_at,trigger_id,triggered_at,severity,fingerprint,snapshot"
STATE_SQL = """INSERT INTO analysis_state VALUES(?,?,?,?,?) ON CONFLICT(source) DO UPDATE SET
        revision=excluded.revision,event_id=excluded.event_id,gateway_id=excluded.gateway_id,summary=excluded.summary"""


class InputsChanged(Exception):
    pass


def inputs(db, source):
    return (
        db.run("SELECT max(id) FROM imports WHERE source=?", (source,)).scalar(),
        db.run("SELECT max(id) FROM rule_versions").scalar(),
        db.run("SELECT * FROM analysis_state WHERE source=?", (source,)).first(),
    )


def prepare(db):
    db.staged = True
    db.run("CREATE TEMP TABLE projections(id INTEGER PRIMARY KEY,correlation,peers)")
    db.run(f"CREATE TEMP TABLE new_alerts AS SELECT {ALERT_FIELDS} FROM alerts WHERE 0")
    db.run(
        "CREATE UNIQUE INDEX temp.new_fingerprints ON new_alerts(fingerprint,snapshot)"
    )
    db.run("CREATE TEMP TABLE new_refs(alert_id,event_id,role,correlation,peers)")
    db.run("CREATE TEMP TABLE revived(id INTEGER PRIMARY KEY)")


def finish(db, source, state=None):
    if db.staged:
        db.next_state = state
        return
    if state:
        db.run(STATE_SQL, state)
    db.run("UPDATE imports SET analyzed=1 WHERE source=? AND analyzed=0", (source,))


def publish(db, source, state):
    if state:
        db.run("""UPDATE events SET (correlation,peers)=(SELECT correlation,peers
          FROM projections WHERE id=events.id) WHERE id IN (SELECT id FROM projections)""")
        db.run("UPDATE alerts SET current=0 WHERE id IN (SELECT id FROM retired)")
        db.run(
            "UPDATE alerts SET current=1 WHERE current=0 AND id IN (SELECT id FROM revived)"
        )
        # Allocate real IDs under the write lock, after other sources may have committed.
        base = db.run("SELECT coalesce(max(id),0) FROM alerts").scalar()
        db.run(
            f"""INSERT INTO alerts(id,{ALERT_FIELDS})
            SELECT rowid+?,{ALERT_FIELDS} FROM new_alerts ORDER BY rowid""",
            (base,),
        )
        db.run(
            """INSERT INTO alert_events(alert_id,event_id,role,correlation,peers)
            SELECT alert_id+?,event_id,role,correlation,peers FROM new_refs""",
            (base,),
        )
    finish(db, source, state)


def require_writer(db, actor):
    if not db.run(
        "SELECT 1 FROM users WHERE name=? AND enabled=1 AND role IN ('admin','analyst')",
        (actor,),
    ).first():
        raise PermissionError


@contextmanager
def staged_analysis(engine, job, analyze):
    source = job["source"]
    with engine.connect() as conn:
        # TEMP tables are private to this physical connection. Discard on every exit.
        conn.detach()
        with unit(conn) as snapshot:
            require_writer(snapshot, job["actor"])
            original = inputs(snapshot, source)
            prepare(snapshot)
            result = analyze(snapshot, source, full=job["full"])
        with unit(conn, True, wait_for_writer=True) as db:
            require_writer(db, job["actor"])
            if original != inputs(db, source):
                raise InputsChanged
            publish(db, source, snapshot.next_state)
            yield db, result
