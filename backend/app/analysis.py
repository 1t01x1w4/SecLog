"""Atomic per-source incremental analysis. IDs track arrivals; UTC tracks evidence."""

import json
from datetime import datetime
from functools import lru_cache

from .correlation import WINDOW as GATEWAY_WINDOW
from .correlation import correlate
from .detection import VERSION, classify
from .generations import ensure_consistent
from .peers import WINDOW as PEER_WINDOW
from .peers import build_peers, usable_address
from .policy import policies, revision
from .snapshots import blocks, save_alerts
from .staging import finish

REVISION = VERSION + "/links-1"
PAGE_SIZE = 4096


def backfill(db, source, reclassify):
    """Upgrade legacy rows lazily. Pre-005 rows have no detector value."""
    address = lru_cache(maxsize=4096)(usable_address)
    cursor = 0
    condition = "" if reclassify else "AND detector IS NULL"
    while True:
        rows = (
            db.run(
                f"""SELECT id,source_event_id,kind,host,logon_type,observed_ip,actor_id,object_id,action,outcome
            FROM events WHERE source=? AND id>? {condition} ORDER BY id LIMIT ?""",
                (source, cursor, PAGE_SIZE),
            )
            .mappings()
            .all()
        )
        if not rows:
            break
        db.run(
            "UPDATE events SET detector=?,rule_group=?,peer_ip=? WHERE id=?",
            [(*classify(row, address), row["id"]) for row in rows],
        )
        cursor = rows[-1]["id"]


def ranges(rows, width):
    """Merge overlapping neighborhoods per address before querying old rows."""
    previous = start = end = None
    for addr, stamp in rows:
        t = datetime.fromisoformat(stamp)
        try:
            lo, hi = t - width, t + width
        except OverflowError:
            # Imported application events never occupy the extreme calendar years.
            continue
        if previous is not None and (addr != previous or lo > end):
            yield (
                previous,
                start.isoformat(timespec="microseconds"),
                end.isoformat(timespec="microseconds"),
            )
            previous = None
        if previous is None:
            previous, start = addr, lo
        end = hi
    if previous is not None:
        yield (
            previous,
            start.isoformat(timespec="microseconds"),
            end.isoformat(timespec="microseconds"),
        )


def mark_affected(db, source, event_id, gateway_id):
    db.run("CREATE TEMP TABLE affected(id INTEGER PRIMARY KEY)")
    db.run(
        "CREATE TEMP TABLE dirty_groups(rule,grp,can_trigger,PRIMARY KEY(rule,grp)) WITHOUT ROWID"
    )
    db.run(
        "INSERT INTO affected SELECT id FROM events WHERE source=? AND id>?",
        (source, event_id),
    )
    # Duplicate IDs invalidate earlier exact matches regardless of elapsed time.
    for table, after in (
        ("events INDEXED BY event_cursor", event_id),
        ("gateway INDEXED BY gateway_cursor", gateway_id),
    ):
        db.run(
            f"""INSERT OR IGNORE INTO affected
            SELECT id FROM events INDEXED BY event_request WHERE source=? AND kind='audit' AND request_id<>''
            AND request_id IN (SELECT request_id FROM {table} WHERE source=? AND id>? AND request_id<>'')""",
            (source, source, after),
        )
    # Only another log kind can acquire a new peer. Merge windows of the same
    # address and kind to avoid a join proportional to every possible pair.
    for kind in ("audit", "linux", "windows"):
        rows = db.run(
            """SELECT peer_ip,occurred_at_utc FROM events INDEXED BY event_cursor
            WHERE source=? AND id>? AND peer_ip IS NOT NULL AND kind=? ORDER BY peer_ip,occurred_at_utc""",
            (source, event_id, kind),
        )
        for chunk in blocks(ranges(rows, PEER_WINDOW)):
            db.run(
                """INSERT OR IGNORE INTO affected SELECT id FROM events INDEXED BY peer_time
                WHERE source=? AND peer_ip=? AND kind IN ('audit','linux','windows') AND kind<>?
                AND occurred_at_utc BETWEEN ? AND ? AND id<=?""",
                [(source, addr, kind, lo, hi, event_id) for addr, lo, hi in chunk],
            )
    rows = db.run(
        """SELECT observed_ip,occurred_at_utc FROM gateway INDEXED BY gateway_cursor
        WHERE source=? AND id>? ORDER BY observed_ip,occurred_at_utc""",
        (source, gateway_id),
    )
    for chunk in blocks(ranges(rows, GATEWAY_WINDOW)):
        db.run(
            """INSERT OR IGNORE INTO affected SELECT id FROM events INDEXED BY audit_address
            WHERE source=? AND kind='audit' AND observed_ip=? AND occurred_at_utc BETWEEN ? AND ? AND id<=?""",
            [(source, addr, lo, hi, event_id) for addr, lo, hi in chunk],
        )


def state_of(link):
    return json.loads(link)["state"] if link else "unmatched"


def project(db, source, summary, after, has_gateway, kinds):
    incremental = after is not None
    scope = (
        "affected d CROSS JOIN events e ON e.id=d.id"
        if incremental
        else "events e INDEXED BY events_time"
    )
    rows = db.run(
        f"""SELECT e.id,e.kind,e.occurred_at_utc,e.action,e.object_id,e.observed_ip,
        e.request_id,e.peer_ip,e.correlation,e.peers,e.detector,e.rule_group,e.outcome
        FROM {scope} WHERE e.source=? ORDER BY e.occurred_at_utc,e.source_event_id""",
        (source,),
    ).mappings()
    scanned = 0
    counts = summary["correlations"]
    for page in blocks(rows, PAGE_SIZE):
        db.yield_to_writers()
        scanned += len(page)
        audit = [e for e in page if e["kind"] == "audit"]
        links = correlate(db, source, audit) if has_gateway and audit else {}
        peers = build_peers(db, source, page, kinds)
        updates = []
        dirty = set()
        for e in page:
            num = e["id"]
            link, peer = links.get(num), peers.get(num)
            old_link, old_peer = e["correlation"], e["peers"]
            changed = link != old_link or peer != old_peer
            existing = incremental and num <= after
            if changed:
                if db.staged:
                    updates.append(
                        (link, peer, num, old_link is not None or old_peer is not None)
                    )
                else:
                    updates.append((link, peer, num))
            if not existing or changed:
                if e["kind"] == "audit":
                    if existing:
                        counts[state_of(old_link)] -= 1
                    counts[state_of(link)] += 1
                summary["events_with_peers"] += bool(peer) - bool(existing and old_peer)
                if incremental and e["detector"]:
                    trigger = e["detector"] in ("R02", "R03") or e["outcome"] == "FAIL"
                    dirty.add((e["detector"], e["rule_group"], trigger))
        if updates:
            if db.staged:
                db.insert_many(
                    "projections", "correlation,peers,id,had_values", updates
                )
            else:
                db.run("UPDATE events SET correlation=?,peers=? WHERE id=?", updates)
        if dirty:
            db.insert_many(
                "dirty_groups",
                "rule,grp,can_trigger",
                dirty,
                conflict="ON CONFLICT DO UPDATE SET can_trigger=max(can_trigger,excluded.can_trigger)",
            )
    if incremental:
        # A successful login can only change an existing alert or one whose failures also changed.
        db.run(
            """DELETE FROM dirty_groups WHERE can_trigger=0 AND NOT EXISTS (
             SELECT 1 FROM alerts INDEXED BY active_groups WHERE source=? AND current=1
             AND rule=dirty_groups.rule AND group_key=dirty_groups.grp)""",
            (source,),
        )
    return scanned


def analyze(db, source, *, full=False):
    ensure_consistent(db)
    db.one("SELECT id FROM imports WHERE source=?", source)
    prior = (
        db.run("SELECT * FROM analysis_state WHERE source=?", (source,))
        .mappings()
        .first()
    )
    high = db.run(
        """SELECT coalesce((SELECT max(id) FROM events WHERE source=?),0),
        coalesce((SELECT max(id) FROM gateway WHERE source=?),0)""",
        (source, source),
    ).one()
    settings = policies(db)
    versions = {key: item["version"] for key, item in settings.items()}
    active = revision(REVISION, settings)
    compatible = prior is not None and prior["revision"] == active
    incremental = compatible and not full
    if incremental:
        summary = json.loads(prior["summary"])
        if high == (prior["event_id"], prior["gateway_id"]):
            finish(db, source)
            summary["rule_versions"] = versions
            return dict(summary, mode="unchanged", scanned=0, added=0, superseded=0)
        mark_affected(db, source, prior["event_id"], prior["gateway_id"])
    else:
        if not prior or prior["revision"].split("/rules-")[0] != REVISION:
            backfill(db, source, prior is not None)
        summary = {
            "version": VERSION,
            "counts": dict.fromkeys(("R01", "R02", "R03"), 0),
            "correlations": dict.fromkeys(
                ("matched", "candidate", "conflict", "unmatched"), 0
            ),
            "events_with_peers": 0,
        }
    summary["rule_versions"] = versions
    kinds = {
        r[0]
        for r in db.run(
            "SELECT DISTINCT kind FROM imports WHERE source=? AND added>0", (source,)
        )
    }
    for kind, rule in (("linux", "R04"), ("windows", "R05")):
        if kind in kinds:
            summary["counts"].setdefault(rule, 0)
    summary["counts"] = dict(sorted(summary["counts"].items()))
    scanned = project(
        db,
        source,
        summary,
        prior["event_id"] if incremental else None,
        high[1] > 0,
        kinds - {"nginx"},
    )
    added, superseded = save_alerts(
        db, source, incremental, summary["counts"], settings
    )
    if incremental:
        db.run("DROP TABLE dirty_groups")
        db.run("DROP TABLE affected")
    finish(db, source, (source, active, *high, json.dumps(summary)))
    return dict(
        summary,
        mode="incremental" if incremental else "full",
        scanned=scanned,
        added=added,
        superseded=superseded,
    )
