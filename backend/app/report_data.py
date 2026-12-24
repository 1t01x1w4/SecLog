"""Bounded report passes. Use a private, disk-backed SQLite file for high cardinality data."""

import json
from collections import Counter
from functools import lru_cache
from itertools import islice

from .correlation import enrich
from .peers import attach_peers

# Keep the position range as the outer loop, including on a very small case
# in a large database. Only the original added line is cited in reports.
SOURCE = """
    FROM case_timeline t
    CROSS JOIN events e ON e.id=t.event_id
    CROSS JOIN import_rows r ON r.event_id=e.id AND r.status='added'
    CROSS JOIN imports i ON i.id=r.import_id
    WHERE t.case_id=? ORDER BY t.position"""


def main_rows(db, cid):
    return db.run(
        """SELECT e.kind,e.source_event_id,e.occurred_at_utc,e.observed_local,
        e.action,e.outcome,e.actor_id,e.observed_ip,e.host,e.object_id,e.account_domain,
        e.auth_method,e.invalid_user,t.role,r.import_id,r.row_no"""
        + SOURCE,
        (cid,),
    ).mappings()


def windows_rows(db, cid):
    return db.run(
        """SELECT e.source_event_id,e.event_code,e.record_id,e.logon_type,e.failure_status,t.role
        FROM case_timeline t JOIN events e ON t.event_id=e.id
        WHERE t.case_id=? AND e.kind='windows' ORDER BY t.position""",
        (cid,),
    ).mappings()


def related(db, cid):
    """Read only saved alert versions. Split even a single event with many snapshots."""
    cursor = db.run(
        """SELECT ae.alert_id,ae.event_id,ae.correlation,ae.peers,
        e.source_event_id,e.occurred_at_utc FROM case_alerts ca
        JOIN alert_events ae USING(alert_id) JOIN events e ON e.id=ae.event_id
        WHERE ca.case_id=? AND (ae.correlation IS NOT NULL OR ae.peers IS NOT NULL)
        ORDER BY e.occurred_at_utc,e.source_event_id,e.id,ae.alert_id""",
        (cid,),
    ).mappings()
    while batch := list(islice(cursor, 256)):
        index = {
            r["event_id"]: {
                "id": r["event_id"],
                "source_event_id": r["source_event_id"],
                "occurred_at_utc": r["occurred_at_utc"],
            }
            for r in batch
        }
        events = list(index.values())
        attach_peers(db, events, batch)
        enrich(db, events, batch)
        for event in events:
            for group in event["peers"]:
                for peer in group["events"]:
                    yield "peer", event, group, peer
            for link in event["gateway"]:
                for request in link["requests"]:
                    yield "gateway", event, link, request


def summarize(db, cid, scratch):
    scratch.executescript("""
        CREATE TABLE secrets(value TEXT PRIMARY KEY) WITHOUT ROWID;
        CREATE TABLE distinct_values(kind TEXT,value TEXT,PRIMARY KEY(kind,value)) WITHOUT ROWID;
        CREATE TABLE files(batch INTEGER PRIMARY KEY,sha TEXT);
    """)
    lengths = set()
    counts = Counter()

    @lru_cache(maxsize=4096)
    def remember(value):
        if value:
            lengths.add(len(value))
            scratch.execute(
                "INSERT OR IGNORE INTO secrets VALUES(?)", (value.casefold(),)
            )

    @lru_cache(maxsize=4096)
    def distinct(kind, value):
        if value:
            counts[kind] += scratch.execute(
                "INSERT OR IGNORE INTO distinct_values VALUES(?,?)", (kind, value)
            ).rowcount

    @lru_cache(maxsize=256)
    def file(batch, sha):
        scratch.execute("INSERT OR IGNORE INTO files VALUES(?,?)", (batch, sha))

    timezone = None
    for (
        kind,
        action,
        outcome,
        user,
        ip,
        obj,
        req,
        host,
        domain,
        batch,
        sha,
        zone,
    ) in db.run(
        """
        SELECT e.kind,e.action,e.outcome,e.actor_id,e.observed_ip,e.object_id,e.request_id,
        e.host,e.account_domain,r.import_id,i.sha256,i.timezone"""
        + SOURCE,
        (cid,),
    ):
        timezone = timezone or zone
        counts[kind] += 1
        counts[kind, outcome] += 1
        if kind == "audit":
            distinct("users", user)
        if action == "DOWNLOAD" and outcome == "SUCCESS":
            counts["requests"] += 1
            distinct("objects", obj)
        file(batch, sha)
        for value in (user, ip, obj, req, host, domain):
            remember(value)
    for section, _, _, row in related(db, cid):
        counts[section] += 1
        file(row["import_id"], row["sha256"])
        for field in (
            "host",
            "actor_id",
            "account_domain",
            "request_id",
            "observed_ip",
            "object_id",
        ):
            remember(row.get(field))

    def section_rows(key):
        if not counts[key]:
            return ()
        return (
            (event, group, row)
            for section, event, group, row in related(db, cid)
            if key == section
        )

    return lengths, {
        "timezone": timezone,
        "users": counts["users"],
        "objects": counts["objects"],
        "requests": counts["requests"],
        "ssh": counts["linux"],
        "windows": counts["windows"],
        "audit": counts["audit"],
        "failed": counts["linux", "FAIL"],
        "accepted": counts["linux", "SUCCESS"],
        "win_failed": counts["windows", "FAIL"],
        "win_accepted": counts["windows", "SUCCESS"],
        "gateway_count": counts["gateway"],
        "peer_count": counts["peer"],
        "gateway": section_rows("gateway"),
        "peer_rows": section_rows("peer"),
        "files": scratch.execute("SELECT batch,sha FROM files ORDER BY batch"),
        "file_count": scratch.execute("SELECT count(*) FROM files").fetchone()[0],
    }


def formatters(scratch, lengths, display):
    """Assign stable aliases across pages. Match longest secrets before shorter ones."""
    scratch.execute(
        "CREATE TABLE aliases(kind TEXT,value TEXT,label TEXT,PRIMARY KEY(kind,value)) WITHOUT ROWID"
    )
    counters = Counter()
    widths = sorted(lengths, reverse=True)

    @lru_cache(maxsize=4096)
    def alias(prefix, value):
        if not value:
            return "未知"
        if isinstance(value, tuple):
            value = json.dumps(value)
        found = scratch.execute(
            "SELECT label FROM aliases WHERE kind=? AND value=?", (prefix, value)
        ).fetchone()
        if found:
            return found[0]
        counters[prefix] += 1
        label = f"{prefix}{counters[prefix]}"
        scratch.execute("INSERT INTO aliases VALUES(?,?,?)", (prefix, value, label))
        return label

    @lru_cache(maxsize=256)
    def redact(text):
        parts = []
        i = 0
        while i < len(text):
            for width in widths:
                if i + width > len(text):
                    continue
                value = text[i : i + width].casefold()
                if scratch.execute(
                    "SELECT 1 FROM secrets WHERE value=?", (value,)
                ).fetchone():
                    parts.append("〔隐去〕")
                    i += width
                    break
            else:
                parts.append(text[i])
                i += 1
        return display("".join(parts))

    def account(event):
        if event["kind"] == "windows":
            return (
                alias("Windows账号", (event["account_domain"], event["actor_id"]))
                if event["actor_id"]
                else "未知"
            )
        return alias(
            "SSH账号" if event["kind"] == "linux" else "应用账号", event["actor_id"]
        )

    return {"alias": alias, "redact": redact, "account": account, "display": display}
