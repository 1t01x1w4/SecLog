"""Compute against a WAL snapshot. Only publish a still-current result."""

from contextlib import contextmanager
from time import perf_counter

from .db import unit
from .generations import (
    ALERT_FIELDS,
    checkpoint,
    managed_checkpoints,
    recover,
    reserve,
    write_chunks,
)

STATE_SQL = """INSERT INTO analysis_state VALUES(?,?,?,?,?,?) ON CONFLICT(source) DO UPDATE SET
        revision=excluded.revision,event_id=excluded.event_id,gateway_id=excluded.gateway_id,summary=excluded.summary,generation=excluded.generation"""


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
    db.run(
        "CREATE TEMP TABLE projections(id INTEGER PRIMARY KEY,correlation,peers,had_values)"
    )
    db.run(f"CREATE TEMP TABLE new_alerts AS SELECT {ALERT_FIELDS} FROM alerts WHERE 0")
    db.next_alert = 1
    db.run("CREATE TEMP TABLE new_refs(alert_id,event_id,role,correlation,peers)")
    db.run("CREATE TEMP TABLE revived(id INTEGER PRIMARY KEY)")


def finish(db, source, state=None, generation=None):
    if db.staged:
        db.next_state = state
        return
    if state:
        db.run(STATE_SQL, (*state, generation))
    db.run("UPDATE imports SET analyzed=1 WHERE source=? AND analyzed=0", (source,))


def publish(db, source, state):
    generation = None
    if state:
        generation = db.one("SELECT generation FROM publication WHERE slot=1")[
            "generation"
        ]
        db.run("UPDATE publication SET published=1 WHERE slot=1")
    finish(db, source, state, generation)


def require_writer(db, actor):
    if not db.run(
        "SELECT 1 FROM users WHERE name=? AND enabled=1 AND role IN ('admin','analyst')",
        (actor,),
    ).first():
        raise PermissionError


@contextmanager
def staged_analysis(engine, job, analyze):
    with engine.connect() as conn:
        # TEMP tables are private to this physical connection. Discard on every exit.
        conn.detach()
        # Bound the worker's caches independently of the request pool. Keep
        # small staging tables off disk; large generations still spill to TEMP.
        with conn.begin():
            conn.exec_driver_sql("PRAGMA main.cache_size=-24576")
            conn.exec_driver_sql("PRAGMA temp.cache_size=-8192")
        with managed_checkpoints(conn), build(conn, job, analyze) as prepared:
            yield prepared


@contextmanager
def build(conn, job, analyze):
    source = job["source"]
    # A previous job may have committed but failed to discard its journal.
    recover(conn)
    with unit(conn) as snapshot:
        require_writer(snapshot, job["actor"])
        original = inputs(snapshot, source)
        prepare(snapshot)
        result = analyze(snapshot, source, full=job["full"])

    def validate(db):
        require_writer(db, job["actor"])
        if original != inputs(db, source):
            raise InputsChanged

    state = snapshot.next_state
    reserved = False
    try:
        if state:
            with unit(conn, True, wait_for_writer=True) as db:
                validate(db)
                base = reserve(db, job)
            reserved = True
            start = perf_counter()
            result["max_batch_ms"] = write_chunks(conn, base)
            result["write_ms"] = round((perf_counter() - start) * 1000, 2)
            for name in ("checkpoint_ms", "max_checkpoint_ms"):
                result[name] = round(conn.info[name], 2)
            result["generation"] = job["id"]
        elif original[2] and original[2].generation is not None:
            result["generation"] = original[2].generation
        with unit(conn, True, wait_for_writer=True) as db:
            validate(db)
            publish(db, source, state)
            yield db, result
    finally:
        if reserved:
            recover(conn)
    checkpoint(conn)
