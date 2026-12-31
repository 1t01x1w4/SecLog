"""Persist analysis results in bounded batches within the source's write transaction."""

import hashlib
import json
from datetime import datetime, timedelta
from itertools import chain, islice

from .detection import RULES, spans
from .generations import ALERT_FIELDS
from .ingest import digest

BLOCK = 500


def blocks(rows, size=BLOCK):
    iterator = iter(rows)
    while chunk := list(islice(iterator, size)):
        yield chunk


def plan(db, source, incremental, settings):
    """Store only trigger spans, ordered globally even if groups finish out of order."""
    db.run("""CREATE TEMP TABLE plans(rule,grp,stamp,trigger_id,lower_bound,last_stamp,
              PRIMARY KEY(stamp,trigger_id)) WITHOUT ROWID""")
    if incremental:
        scope = """dirty_groups d CROSS JOIN events e INDEXED BY detection_order
            WHERE e.source=? AND e.detector=d.rule AND e.rule_group=d.grp"""
    else:
        scope = "events e INDEXED BY detection_order WHERE e.source=? AND e.detector>''"
    rows = db.run(
        f"""SELECT e.detector,e.rule_group,e.occurred_at_utc,e.source_event_id,e.object_id
        FROM {scope} AND (e.detector IN ('R02','R03') OR e.outcome='FAIL')
        ORDER BY e.detector,e.rule_group,e.occurred_at_utc,e.source_event_id""",
        (source,),
    )
    db.insert_many(
        "plans",
        "rule,grp,stamp,trigger_id,lower_bound,last_stamp",
        spans(rows, settings),
    )


def references(db, source, span):
    rule, group, stamp, _, lower, end = span
    projection = "e.correlation,e.peers"
    join = ""
    if db.staged:
        projection = """CASE WHEN p.id IS NULL THEN e.correlation ELSE p.correlation END,
                        CASE WHEN p.id IS NULL THEN e.peers ELSE p.peers END"""
        join = "LEFT JOIN projections p ON p.id=e.id"
    query = f"""SELECT e.id,{projection},occurred_at_utc FROM events e INDEXED BY detection_order {join}
        WHERE source=? AND detector=? AND rule_group=? AND occurred_at_utc>? AND occurred_at_utc<=?
        AND (detector IN ('R02','R03') OR outcome=?)
        ORDER BY occurred_at_utc,source_event_id"""
    for eid, link, peers, ts in db.run(
        query, (source, rule, group, lower, end, "FAIL")
    ):
        yield eid, "触发", link, peers, ts
    if rule not in ("R02", "R03"):
        until = (datetime.fromisoformat(stamp) + timedelta(minutes=10)).isoformat(
            timespec="microseconds"
        )
        for eid, link, peers, ts in db.run(
            query, (source, rule, group, stamp, until, "SUCCESS")
        ):
            yield eid, "上下文", link, peers, ts


def snapshot(db, source, span):
    """Keep the 001/002/004 JSON representation byte-for-byte, including separators."""
    refs = references(db, source, span)
    small = list(islice(refs, BLOCK + 1))
    start = small[0][4]
    width = 2
    for row in chain(small, refs):
        if row[3]:
            width = 4
        elif row[2]:
            width = max(width, 3)
    if len(small) <= BLOCK:
        return start, digest([r[:width] for r in small]), [r[:4] for r in small]
    # Replay oversized evidence from the same transaction instead of retaining it.
    h = hashlib.sha256(b"[")
    encode = json.JSONEncoder(ensure_ascii=False).encode
    for i, row in enumerate(references(db, source, span)):
        if i:
            h.update(b", ")
        h.update(encode(row[:width]).encode())
    h.update(b"]")
    return start, h.hexdigest(), None


def lookup(db, keys):
    marks = ",".join("?" for _ in keys)
    return {
        (fp, signature): aid
        for fp, signature, aid in db.run(
            f"SELECT fingerprint,snapshot,id FROM alerts WHERE fingerprint IN ({marks})",
            tuple(fp for fp, _ in keys),
        )
        if (fp, signature) in keys
    }


def flush(db, source, pending, settings):
    db.yield_to_writers()
    known = lookup(db, pending)
    if known:
        ids = [(aid,) for aid in known.values()]
        db.run("DELETE FROM retired WHERE id=?", ids)
        if db.staged:
            db.insert_many("revived", "id", ids)
        else:
            db.run("UPDATE alerts SET current=1 WHERE id=? AND current=0", ids)
    fresh = {key: value for key, value in pending.items() if key not in known}
    if not fresh:
        return 0

    def alerts():
        for key, (span, start, _) in fresh.items():
            rule, group, ts, trigger, _, end = span
            yield (
                source,
                rule,
                settings[rule]["version"],
                group,
                start,
                end,
                trigger,
                ts,
                RULES[rule][2],
                *key,
            )

    if db.staged:
        # Assign stable local IDs once. The final table still enforces uniqueness.
        ids = {key: i for i, key in enumerate(fresh, db.next_alert)}
        db.insert_many(
            "new_alerts",
            "rowid," + ALERT_FIELDS,
            ((i, *row) for i, row in enumerate(alerts(), db.next_alert)),
        )
        db.next_alert += len(fresh)
    else:
        db.insert_many("alerts", ALERT_FIELDS, alerts())
        ids = lookup(db, fresh)

    def evidence():
        for key, (span, _, refs) in fresh.items():
            rows = refs if refs is not None else references(db, source, span)
            for row in rows:
                yield ids[key], *row[:4]

    db.insert_many(
        "new_refs" if db.staged else "alert_events",
        "alert_id,event_id,role,correlation,peers",
        evidence(),
    )
    return len(fresh)


def save_alerts(db, source, incremental, counts, settings):
    plan(db, source, incremental, settings)
    db.run("CREATE TEMP TABLE retired(id INTEGER PRIMARY KEY,rule TEXT)")
    if incremental:
        db.run(
            """INSERT INTO retired SELECT a.id,a.rule FROM dirty_groups d
            CROSS JOIN alerts a INDEXED BY active_groups WHERE a.source=? AND a.current=1
            AND a.rule=d.rule AND a.group_key=d.grp""",
            (source,),
        )
        for rule, n in db.run("SELECT rule,count(*) FROM retired GROUP BY rule"):
            counts[rule] -= n
    else:
        db.run(
            "INSERT INTO retired SELECT id,rule FROM alerts WHERE source=? AND current=1",
            (source,),
        )
    # The digest still identifies the alert publicly. A fixed-width prefix
    # clusters a new rule version's writes on adjacent unique-index pages.
    boundary = db.run(
        "SELECT legacy_through FROM alert_layout WHERE slot=1"
    ).scalar_one()
    prefixes = {
        rule: f"v{row['id']:016x}:" if row["id"] > boundary else ""
        for rule, row in settings.items()
    }
    pending = {}
    added = 0
    buffered = 0
    for span in db.run("SELECT * FROM plans ORDER BY stamp,trigger_id"):
        rule, group, _, trigger, _, _ = span
        counts[rule] += 1
        fp = prefixes[rule] + digest(
            [settings[rule]["version"], source, rule, group, trigger]
        )
        start, signature, refs = snapshot(db, source, span)
        pending[fp, signature] = span, start, refs
        buffered += len(refs) if refs else BLOCK
        if len(pending) >= BLOCK or buffered >= 4096:
            added += flush(db, source, pending, settings)
            pending.clear()
            buffered = 0
    if pending:
        added += flush(db, source, pending, settings)
    if db.staged:
        return added, db.run("SELECT count(*) FROM retired").scalar()
    superseded = db.run(
        "UPDATE alerts SET current=0 WHERE id IN (SELECT id FROM retired)"
    ).rowcount
    db.run("DROP TABLE retired")
    db.run("DROP TABLE plans")
    return added, superseded
