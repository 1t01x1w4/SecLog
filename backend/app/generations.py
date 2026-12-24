"""Bounded write transactions; readers keep seeing the old generation until commit."""

from fastapi import HTTPException

from .db import unit

BATCH = 3000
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


def write_events(db, lo, hi):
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


def write_chunks(conn, base):
    for table in ("projections", "retired", "revived", "new_alerts", "new_refs"):
        # New fingerprints touch nonsequential unique index pages.
        limit = min(BATCH, 1000) if table == "new_alerts" else BATCH
        lo = 0
        while True:
            # Keyset scan the connection-private TEMP table outside the writer lock.
            with unit(conn) as db:
                hi = db.run(
                    f"SELECT max(k) FROM (SELECT rowid k FROM {table} WHERE rowid>? ORDER BY rowid LIMIT ?)",
                    (lo, limit),
                ).scalar()
            if hi is None:
                break
            with unit(conn, True, wait_for_writer=True) as db:
                if table == "projections":
                    write_events(db, lo, hi)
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
            lo = hi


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
