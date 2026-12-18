"""Cross-source candidates are separate from rule evidence and request-ID matches."""

import json
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime, timedelta
from ipaddress import ip_address
from operator import itemgetter

WINDOW = timedelta(seconds=120)
PER_KIND = 3
KINDS = ("audit", "linux", "windows")


def usable_address(text):
    if not text:
        return None
    addr = ip_address(text)
    addr = getattr(addr, "ipv4_mapped", None) or addr
    if (
        addr.is_loopback
        or addr.is_unspecified
        or addr.is_multicast
        or addr.is_link_local
    ):
        return None
    return str(addr)


def eligible(event):
    match event["kind"]:
        case "windows":
            return event["logon_type"] in (3, 10)
        case "linux":
            return True
        case "audit":
            return event["action"] in {"LOGIN", "DOWNLOAD"}
    return False


def nearest(rows, t):
    key = itemgetter(0)
    left = bisect_left(rows, t - WINDOW, key=key)
    right = bisect_right(rows, t + WINDOW, key=key)
    mid = bisect_left(rows, t, key=key)
    # Only the closest K rows on either side can reach the final K.
    options = rows[max(left, mid - PER_KIND) : min(right, mid + PER_KIND)]
    options.sort(key=lambda pair: (abs(pair[0] - t), pair))
    return right - left, [num for _, num in options[:PER_KIND]]


HALO_LIMIT = 24000


def indexed_nearest(db, source, addr, kind, t):
    """Dense pages: use the IP index, never materialize a whole time window."""
    lo = (t - WINDOW).isoformat(timespec="microseconds")
    hi = (t + WINDOW).isoformat(timespec="microseconds")
    middle = t.isoformat(timespec="microseconds")
    where = "source=? AND peer_ip=? AND kind=? AND occurred_at_utc BETWEEN ? AND ?"
    args = (source, addr, kind, lo, hi)
    total = db.run(f"SELECT count(*) FROM events WHERE {where}", args).scalar()
    if not total:
        return 0, []
    options = []
    for order in (
        "< ? ORDER BY occurred_at_utc DESC,id DESC",
        ">= ? ORDER BY occurred_at_utc,id",
    ):
        rows = db.run(
            f"SELECT occurred_at_utc,id FROM events WHERE {where} AND occurred_at_utc {order} LIMIT ?",
            (*args, middle, PER_KIND),
        )
        options.extend((datetime.fromisoformat(stamp), num) for stamp, num in rows)
    options.sort(key=lambda pair: (abs(pair[0] - t), pair))
    return total, [num for _, num in options[:PER_KIND]]


def build_peers(db, source, events, kinds):
    """Targets are sorted by UTC. Include both page edges, even for late data."""
    targets = [e for e in events if e["peer_ip"]]
    if not targets or len(kinds) < 2:
        return {}
    lo = datetime.fromisoformat(targets[0]["occurred_at_utc"]) - WINDOW
    hi = datetime.fromisoformat(targets[-1]["occurred_at_utc"]) + WINDOW
    rows = db.run(
        """SELECT peer_ip,kind,occurred_at_utc,id FROM events INDEXED BY events_time
        WHERE source=? AND occurred_at_utc BETWEEN ? AND ? AND peer_ip IS NOT NULL
        LIMIT ?""",
        (
            source,
            lo.isoformat(timespec="microseconds"),
            hi.isoformat(timespec="microseconds"),
            HALO_LIMIT + 1,
        ),
    )
    groups = defaultdict(list)
    dense = False
    for i, (ip, kind, stamp, num) in enumerate(rows):
        if i == HALO_LIMIT:
            dense = True
            groups.clear()
            break
        groups[ip, kind].append((datetime.fromisoformat(stamp), num))
    rows.close()
    for group in groups.values():
        group.sort()
    encode = json.JSONEncoder(separators=(",", ":")).encode
    cache = {}
    result = {}
    for event in targets:
        ip, kind, stamp = event["peer_ip"], event["kind"], event["occurred_at_utc"]
        key = ip, kind, stamp
        if key not in cache:
            t = datetime.fromisoformat(stamp)
            matches = {}
            for other in KINDS:
                if other == kind or other not in kinds:
                    continue
                total, ids = (
                    indexed_nearest(db, source, ip, other, t)
                    if dense
                    else nearest(groups.get((ip, other), []), t)
                )
                if total:
                    matches[other] = {"total": total, "ids": ids}
            cache[key] = encode(matches) if matches else None
        if cache[key]:
            result[event["id"]] = cache[key]
    return result


def attach_peers(db, events, snapshots=None):
    if snapshots is None:
        snapshots = [
            {"event_id": event["id"], "peers": event.get("peers")} for event in events
        ]
    index = {e["id"]: e for e in events}
    for event in events:
        for field in ("peer_ip", "detector", "rule_group"):
            event.pop(field, None)
        event["peers"] = []
    ids = set()
    for snap in snapshots:
        if not snap["peers"]:
            continue
        for kind, group in json.loads(snap["peers"]).items():
            ids.update(group["ids"])
            index[snap["event_id"]]["peers"].append(
                dict(group, kind=kind, alert_id=snap.get("alert_id"))
            )
    numbers = sorted(ids)
    lookup = {}
    for start in range(0, len(numbers), 500):
        batch = numbers[start : start + 500]
        marks = ",".join("?" for _ in batch)
        rows = db.rows(
            f"""SELECT e.id,e.source_event_id,e.kind,e.action,e.outcome,e.host,e.actor_id,
            e.account_domain,e.event_code,e.record_id,e.logon_type,e.occurred_at_utc,
            r.import_id,r.row_no,i.sha256 FROM events e
            JOIN import_rows r ON e.id=r.event_id AND r.status='added'
            JOIN imports i ON i.id=r.import_id WHERE e.id IN ({marks})""",
            *batch,
        )
        lookup.update({r["id"]: r for r in rows})
    for event in events:
        for group in event["peers"]:
            t = datetime.fromisoformat(event["occurred_at_utc"])
            group["events"] = []
            for num in group.pop("ids"):
                row = lookup[num]
                delta = datetime.fromisoformat(row["occurred_at_utc"]) - t
                group["events"].append(dict(row, delta_seconds=delta.total_seconds()))
