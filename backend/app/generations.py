"""Bounded write transactions; readers keep seeing the old generation until commit."""

from contextlib import contextmanager
from time import perf_counter, sleep

from fastapi import HTTPException

from .db import unit

BATCH = 3000
CHECKPOINT_INTERVAL = 4
INDEXED_CHECKPOINT_ROWS = 512
FOREGROUND_GRACE = 0.040
PINNED_FRAMES = 16_384
LARGE_ALERT_HISTORY = 50_000
INDEXED_ALERT_BATCH = 768
INDEXED_START = 256
NORMAL_GRACE = 0.008
TABLES = ("projections", "retired", "revived", "new_alerts", "new_refs")
ALERT_FIELDS = "source,rule,version,group_key,start_at,end_at,trigger_id,triggered_at,severity,fingerprint,snapshot"


def building(db):
    return db.run("SELECT 1 FROM publication WHERE published=0").scalar() is not None


def alert_table(db):
    return "public_prior_alerts" if building(db) else "public_alerts"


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


def checkpoint(conn):
    # PASSIVE never waits for a pinned reader. A large backlog means the
    # next checkpoint could otherwise compete with foreground fsyncs.
    start = perf_counter()
    with conn.begin():
        _, frames, saved = conn.exec_driver_sql(
            "PRAGMA main.wal_checkpoint(PASSIVE)"
        ).one()
    if "checkpoint_ms" in conn.info:
        elapsed = (perf_counter() - start) * 1000
        conn.info["checkpoint_ms"] += elapsed
        conn.info["max_checkpoint_ms"] = max(conn.info["max_checkpoint_ms"], elapsed)
    return frames - saved


@contextmanager
def managed_checkpoints(conn):
    """Keep automatic WAL backfill out of writer turns for the entire job."""
    active = conn.info["checkpointing"]
    with conn.begin():
        original = conn.exec_driver_sql("PRAGMA wal_autocheckpoint").scalar()
        conn.exec_driver_sql("PRAGMA wal_autocheckpoint=0")
    conn.info.update(checkpoint_ms=0.0, max_checkpoint_ms=0.0)
    active.set()
    try:
        yield
    finally:
        active.clear()
        conn.info.pop("checkpoint_ms")
        conn.info.pop("max_checkpoint_ms")
        with conn.begin():
            conn.exec_driver_sql(f"PRAGMA wal_autocheckpoint={original}")


def write_chunks(conn, base):
    lag = indexed = 0
    backlog = checkpoint(conn)
    gate = conn.info["admission"]

    def schedule(indexed_rows):
        nonlocal lag, backlog, indexed
        # Bound foreground preference, even with a continuous stream of edits.
        pressure = gate.under_pressure()
        delay = gate.publisher_delay()
        if backlog >= PINNED_FRAMES and pressure:
            delay = max(delay, 2 * FOREGROUND_GRACE)
        if delay:
            sleep(delay)
        grace = FOREGROUND_GRACE if pressure else NORMAL_GRACE
        lag += 1
        indexed += indexed_rows
        # Random index leaves cost far more I/O than sequential inserts.
        # Keep the backfill small and give the archive a chance to finish
        # first. Neither waiting nor checkpointing holds a writer ticket.
        if lag >= CHECKPOINT_INTERVAL or indexed >= INDEXED_CHECKPOINT_ROWS:
            gate.quiet.wait(timeout=FOREGROUND_GRACE)
            backlog = checkpoint(conn)
            lag = indexed = 0
        gate.quiet.wait(timeout=grace)

    longest = write_batches(conn, base, schedule)
    if lag:
        checkpoint(conn)
    return longest


def next_limit(limit, ceiling, elapsed, *, floor=1000):
    """Use the complete writer turn, including the SQLite commit, as feedback."""
    if elapsed > 0.026:
        return max(min(BATCH, floor, ceiling), limit // 2)
    if elapsed < 0.012:
        return min(ceiling, limit + max(1, limit // 2))
    return limit


def warm_alert_index(db, lo, hi):
    # An existing key range can touch a different leaf of the fingerprint index for
    # every alert. Read those pages on the same connection before BEGIN
    # IMMEDIATE. The INSERT still performs the authoritative uniqueness check.
    db.run(
        """SELECT count(a.id) FROM new_alerts n LEFT JOIN alerts a
        ON a.fingerprint=n.fingerprint AND a.snapshot=n.snapshot
        WHERE n.rowid>? AND n.rowid<=?""",
        (lo, hi),
    ).scalar()


def fresh_partition(db):
    # Fast path only for a single never-published key range. Mixed sources
    # and incremental writes to an existing range retain random-write limits.
    first = db.run("SELECT fingerprint FROM new_alerts LIMIT 1").scalar()
    if not first or len(first) != 82 or first[0] != "v" or first[17] != ":":
        return False
    prefix = first[:18]
    bounds = (prefix, prefix + "g")  # digest characters are hexadecimal
    return (
        not db.run(
            "SELECT 1 FROM alerts WHERE fingerprint>=? AND fingerprint<? LIMIT 1",
            bounds,
        ).first()
        and not db.run(
            "SELECT 1 FROM new_alerts WHERE fingerprint<? OR fingerprint>=? LIMIT 1",
            bounds,
        ).first()
    )


def write_batches(conn, base, after_commit):
    longest = {}
    for table in TABLES:
        large_index = table == "new_alerts" and base >= LARGE_ALERT_HISTORY
        if large_index:
            with unit(conn) as db:
                large_index = not fresh_partition(db)
        ceiling = 3000 if table == "new_alerts" else 9000
        if large_index:
            ceiling = INDEXED_ALERT_BATCH
        limit = (
            min(BATCH, ceiling, INDEXED_START) if large_index else min(BATCH, ceiling)
        )
        lo = 0
        while True:
            # Scan the private table outside the writer lock.
            with unit(conn) as db:
                lo, hi, compact = chunk_bounds(db, table, lo, limit)
                if large_index and hi > lo:
                    warm_alert_index(db, lo, hi)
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
            longest[table] = max(longest.get(table, 0), round(elapsed * 1000, 2))
            limit = next_limit(
                limit, ceiling, elapsed, floor=128 if large_index else 1000
            )
            if large_index:
                gate = conn.info["admission"]
                if gate.under_pressure():
                    limit = min(limit, INDEXED_START)
                elif not gate.quiet.is_set():
                    limit = min(limit, INDEXED_START + INDEXED_START // 2)
            after_commit(hi - lo if large_index else 0)
            lo = hi
    return longest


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
