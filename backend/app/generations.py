"""Bounded write transactions; readers keep seeing the old generation until commit."""

from concurrent.futures import ThreadPoolExecutor
from time import perf_counter

from fastapi import HTTPException

from .db import PUBLICATION_WAL_PAGES, unit

BATCH = 3000
CHECKPOINT_THRESHOLD = 10_000
CHECKPOINT_LAG = 3
TABLES = ("projections", "retired", "revived", "new_alerts", "new_refs")
ALERT_FIELDS = "source,rule,version,group_key,start_at,end_at,trigger_id,triggered_at,severity,fingerprint,snapshot"


def building(db):
    return db.run("SELECT 1 FROM publication WHERE published=0").scalar() is not None


def alert_table(db):
    return "prior_alerts" if building(db) else "alerts"


def restore_page(db, rows):
    if not rows or not building(db):
        return
    ids = {r["id"]: r for r in rows}
    marks = ",".join("?" for _ in ids)
    for eid, link, peers in db.run(
        f"SELECT id,correlation,peers FROM previous_events WHERE id IN ({marks})",
        tuple(ids),
    ):
        ids[eid].update(correlation=link, peers=peers)
    for (eid,) in db.run(
        f"""SELECT e.id FROM events e WHERE e.id IN ({marks})
        AND e.id <= (SELECT last_id FROM previous_empty
                     WHERE first_id<=e.id ORDER BY first_id DESC LIMIT 1)""",
        tuple(ids),
    ):
        ids[eid].update(correlation=None, peers=None)


def ensure_consistent(db):
    if building(db):
        raise HTTPException(409, "后台结果正在发布，请稍后重试")


def reserve(db, job):
    base = db.run("SELECT coalesce(max(id),0) FROM alerts").scalar()
    db.run(
        "INSERT INTO publication(slot,generation,source,base) VALUES(1,?,?,?)",
        (job["id"], job["source"], base),
    )
    return base


def write_events(db, lo, hi, compact):
    if compact:
        db.run("INSERT INTO previous_empty VALUES(?,?)", (lo + 1, hi))
        db.run(
            """UPDATE events SET (correlation,peers)=(SELECT correlation,peers
            FROM projections WHERE id=events.id) WHERE id>? AND id<=?""",
            (lo, hi),
        )
        return
    db.run(
        """INSERT INTO previous_events SELECT e.id,e.correlation,e.peers
        FROM projections p CROSS JOIN events e ON e.id=p.id WHERE p.id>? AND p.id<=?""",
        (lo, hi),
    )
    db.run(
        """UPDATE events SET (correlation,peers)=(SELECT correlation,peers
        FROM projections WHERE id=events.id) WHERE id IN
        (SELECT id FROM projections WHERE id>? AND id<=?)""",
        (lo, hi),
    )


def write_flags(db, table, lo, hi):
    flag = int(table == "revived")
    db.run(
        f"""INSERT INTO previous_alerts SELECT a.id,a.current FROM {table} t
        CROSS JOIN alerts a ON a.id=t.id WHERE t.id>? AND t.id<=? AND a.current<>?""",
        (lo, hi, flag),
    )
    db.run(
        f"""UPDATE alerts SET current=? WHERE current<>? AND id IN
         (SELECT id FROM {table} WHERE id>? AND id<=?)""",
        (flag, flag, lo, hi),
    )


def chunk_bounds(db, table, lo, limit):
    """Return (exclusive low, inclusive high, may undo as one empty range)."""
    if table in ("new_alerts", "new_refs"):
        # Append-only TEMP rows have consecutive IDs, even across insert_many calls.
        end = db.run(f"SELECT max(rowid) FROM {table}").scalar() or 0
        return lo, min(lo + limit, end), False
    if table == "projections":
        first, end, count, old = db.run(
            """SELECT min(id),max(id),count(*),max(had_values)
            FROM (SELECT id,had_values FROM projections WHERE id>? ORDER BY id LIMIT ?)""",
            (lo, limit),
        ).one()
        # Never span an unprojected ID. A gap may belong to another source.
        if count and first + count - 1 == end and not old:
            return first - 1, end, True
        return lo, end, False
    end = db.run(
        f"SELECT max(id) FROM (SELECT id FROM {table} WHERE id>? ORDER BY id LIMIT ?)",
        (lo, limit),
    ).scalar()
    return lo, end, False


def checkpoint(engine):
    # A long reader may pin WAL pages. PASSIVE does not wait for that reader.
    with engine.connect() as helper:
        helper.exec_driver_sql("PRAGMA wal_checkpoint(PASSIVE)").close()


def write_chunks(conn, base):
    # Look only as far as the threshold, including for sparse projection IDs.
    with unit(conn) as db:
        large = any(
            db.run(
                f"SELECT 1 FROM {table} LIMIT 1 OFFSET ?", (CHECKPOINT_THRESHOLD - 1,)
            ).first()
            for table in TABLES
        )
    if not large:
        write_batches(conn, base)
        return

    active = conn.info["checkpointing"]
    with conn.begin():
        conn.exec_driver_sql(f"PRAGMA wal_autocheckpoint={PUBLICATION_WAL_PAGES}")
    active.set()
    try:
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="wal") as pool:
            pending = None
            lag = 0

            def schedule():
                nonlocal pending, lag
                # Allow a queued interactive burst to drain before starting
                # another disk-intensive checkpoint or claiming the next turn.
                gate = conn.info["admission"]
                if not gate.idle.is_set():
                    gate.idle.wait(timeout=0.025)
                # Apply backpressure outside the writer turn. Keep the last
                # few batches from creating a large backlog of dirty WAL pages.
                if pending:
                    lag += 1
                    if not pending.done() and lag < CHECKPOINT_LAG:
                        return
                    pending.result()
                pending = pool.submit(checkpoint, conn.engine)
                lag = 0

            write_batches(conn, base, schedule)
            if pending:
                pending.result()
                if lag:
                    checkpoint(conn.engine)
    finally:
        active.clear()


def write_batches(conn, base, after_commit=None):
    for table in TABLES:
        limit = BATCH
        ceiling = 4000 if table == "new_alerts" else 12000
        lo = 0
        while True:
            # Scan the private table outside the writer lock.
            with unit(conn) as db:
                lo, hi, compact = chunk_bounds(db, table, lo, limit)
            if hi is None or hi <= lo:
                break
            with unit(conn, True, wait_for_writer=True) as db:
                start = perf_counter()
                if table == "projections":
                    write_events(db, lo, hi, compact)
                elif table in ("retired", "revived"):
                    write_flags(db, table, lo, hi)
                elif table == "new_alerts":
                    db.run(
                        f"""INSERT INTO alerts(id,{ALERT_FIELDS})
                        SELECT rowid+?,{ALERT_FIELDS} FROM new_alerts WHERE rowid>? AND rowid<=?""",
                        (base, lo, hi),
                    )
                else:
                    db.run(
                        """INSERT INTO alert_events(alert_id,event_id,role,correlation,peers)
                        SELECT alert_id+?,event_id,role,correlation,peers FROM new_refs
                        WHERE rowid>? AND rowid<=?""",
                        (base, lo, hi),
                    )
                elapsed = perf_counter() - start
            # Target short SQL bursts without counting queueing or passive checkpoints.
            if elapsed < 0.010:
                limit = min(limit * 2, ceiling)
            elif elapsed > 0.025:
                limit = max(limit // 2, min(500, BATCH))
            lo = hi
            if after_commit:
                after_commit()


def drain(conn, statement, args=()):
    while True:
        with unit(conn, True, wait_for_writer=True) as db:
            if db.run(statement, (*args, BATCH)).rowcount < BATCH:
                return


def recover(conn):
    """Idempotent undo for interrupted builds, garbage collection after a flip."""
    with unit(conn) as db:
        row = db.run("SELECT base,published FROM publication").first()
    if not row:
        return
    base, published = row
    if not published:
        drain(
            conn,
            """DELETE FROM alert_events WHERE rowid IN
            (SELECT rowid FROM alert_events WHERE alert_id>? LIMIT ?)""",
            (base,),
        )
        drain(
            conn,
            "DELETE FROM alerts WHERE id IN (SELECT id FROM alerts WHERE id>? LIMIT ?)",
            (base,),
        )
        while True:
            with unit(conn, True, wait_for_writer=True) as db:
                span = db.run(
                    "SELECT first_id,last_id FROM previous_empty ORDER BY first_id LIMIT 1"
                ).first()
                if span is None:
                    break
                db.run(
                    "UPDATE events SET correlation=NULL,peers=NULL WHERE id BETWEEN ? AND ?",
                    tuple(span),
                )
                db.run("DELETE FROM previous_empty WHERE first_id=?", (span[0],))
    else:
        drain(
            conn,
            "DELETE FROM previous_empty WHERE first_id IN (SELECT first_id FROM previous_empty LIMIT ?)",
        )
    for table in ("previous_events", "previous_alerts"):
        while True:
            with unit(conn, True, wait_for_writer=True) as db:
                hi = db.run(
                    f"SELECT max(id) FROM (SELECT id FROM {table} ORDER BY id LIMIT ?)",
                    (BATCH,),
                ).scalar()
                if hi is None:
                    break
                if not published:
                    if table == "previous_events":
                        db.run(
                            """UPDATE events SET (correlation,peers)=(SELECT correlation,peers
                          FROM previous_events WHERE id=events.id) WHERE id IN
                          (SELECT id FROM previous_events WHERE id<=?)""",
                            (hi,),
                        )
                    else:
                        db.run(
                            """UPDATE alerts SET current=(SELECT was_current FROM previous_alerts
                            WHERE id=alerts.id) WHERE id IN (SELECT id FROM previous_alerts WHERE id<=?)""",
                            (hi,),
                        )
                db.run(f"DELETE FROM {table} WHERE id<=?", (hi,))
    with unit(conn, True, wait_for_writer=True) as db:
        db.run("DELETE FROM publication")
