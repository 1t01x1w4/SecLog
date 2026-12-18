"""一次只处理同一来源。存储决策与不可变网关行 ID，详情按需读取原始出处。"""

import json
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from itertools import islice

WINDOW = timedelta(seconds=5)
ID_LIMIT = timedelta(minutes=5)
MAX_LINKS = 5
SUPPORTED = {"DOWNLOAD", "LOGIN", "VERIFY"}


def compatible(event, request):
    return (
        event["action"] in SUPPORTED
        and event["action"] == request["action"]
        and (
            event["action"] == "LOGIN"
            or bool(event["object_id"])
            and event["object_id"] == request["object_id"]
        )
    )


def key(row):
    obj = "" if row["action"] == "LOGIN" else row["object_id"]
    return row["observed_ip"], row["action"], obj


def decision(state, reason, rows, total):
    return {
        "state": state,
        "reason": reason,
        "ids": [r["id"] for r in rows[:MAX_LINKS]],
        "total": total,
    }


def exact(event, rows, total, usage):
    if usage != 1 or total != 1:
        return decision(
            "conflict", "请求 ID 在应用或网关重复，无法唯一对应", rows, total
        )
    row = rows[0]
    if not compatible(event, row):
        return decision(
            "conflict", "请求 ID 相同，但动作、方法或对象不符或无法核实", rows, 1
        )
    if (
        abs(
            datetime.fromisoformat(row["occurred_at_utc"])
            - datetime.fromisoformat(event["occurred_at_utc"])
        )
        > ID_LIMIT
    ):
        return decision("conflict", "请求 ID 相同，但时间差超过 5 分钟", rows, 1)
    reason = "双方请求 ID 唯一且相同，路由吻合，时间差在 5 分钟内"
    if row["observed_ip"] != event["observed_ip"]:
        reason += "；地址不同或缺失，需核实代理"
    return decision("matched", reason, rows, 1)


def fallback(db, source, event):
    if not event["observed_ip"] or event["action"] not in SUPPORTED:
        return None
    rid = event["request_id"]
    t = datetime.fromisoformat(event["occurred_at_utc"])
    clause = "source=? AND observed_ip=? AND action=? AND object_id=? AND occurred_at_utc BETWEEN ? AND ?"
    if rid:
        clause += " AND request_id=''"
    args = (
        source,
        *key(event),
        (t - WINDOW).isoformat(timespec="microseconds"),
        (t + WINDOW).isoformat(timespec="microseconds"),
    )
    rows = (
        db.run(
            f"SELECT id FROM gateway WHERE {clause} ORDER BY occurred_at_utc,id LIMIT ?",
            (*args, MAX_LINKS),
        )
        .mappings()
        .all()
    )
    if not rows:
        return None
    total = (
        len(rows)
        if len(rows) < MAX_LINKS
        else db.run(f"SELECT count(*) FROM gateway WHERE {clause}", args).scalar()
    )
    missing = "网关缺少请求 ID" if rid else "应用缺少请求 ID"
    return decision(
        "candidate",
        missing + "，仅同地址、同路由及对象、时间差不超过 5 秒，身份未确认",
        rows,
        total,
    )


def correlate(db, source, events):
    """One bounded page of application events. Count request IDs across the source."""
    ids = tuple({e["request_id"] for e in events if e["request_id"]})
    usage = {}
    totals = Counter()
    matches = defaultdict(list)
    iterator = iter(ids)
    while chunk := tuple(islice(iterator, 500)):
        marks = ",".join("?" for _ in chunk)
        clause = f"source=? AND request_id<>'' AND request_id IN ({marks})"
        usage.update(
            db.run(
                f"SELECT request_id,count(*) FROM events WHERE {clause} AND kind='audit' GROUP BY request_id",
                (source, *chunk),
            ).all()
        )
        rows = db.run(
            f"""SELECT id,occurred_at_utc,observed_ip,action,object_id,request_id
            FROM gateway WHERE {clause} ORDER BY request_id,occurred_at_utc,id""",
            (source, *chunk),
        ).mappings()
        for row in rows:
            rid = row["request_id"]
            totals[rid] += 1
            if totals[rid] <= MAX_LINKS:
                matches[rid].append(row)
    result = {}
    encode = json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).encode
    for e in events:
        rid = e["request_id"]
        link = (
            exact(e, matches[rid], totals[rid], usage[rid])
            if rid in matches
            else fallback(db, source, e)
        )
        if link:
            result[e["id"]] = encode(link)
    return result


def response_note(status):
    if status == 206:
        return "部分内容响应，不能确认完整文件"
    if status == 499:
        return "客户端关闭连接，传输结果未知"
    if status >= 500:
        return "服务端或网关错误，字节可能来自错误页"
    if status >= 400:
        return "请求失败，字节可能来自错误页"
    if 200 <= status < 300:
        return "成功响应，接收结果未知"
    return "未确认业务响应"


def enrich(db, events, snapshots=None):
    """事件检索使用最近一次分析，案件与告警只展示各自快照。"""
    by_event = {e["id"]: e for e in events}
    if snapshots is None:
        snapshots = [
            {"event_id": e["id"], "correlation": e["correlation"]} for e in events
        ]
    for e in events:
        e.pop("correlation", None)
        e["gateway"] = []
    ids = set()
    for snapshot in snapshots:
        if not snapshot["correlation"]:
            continue
        link = json.loads(snapshot["correlation"])
        link["alert_id"] = snapshot.get("alert_id")
        ids.update(link["ids"])
        by_event[snapshot["event_id"]]["gateway"].append(link)
    lookup = {}
    numbers = sorted(ids)
    for offset in range(0, len(numbers), 500):
        batch = numbers[offset : offset + 500]
        marks = ",".join("?" for _ in batch)
        rows = db.rows(
            f"""SELECT g.id,g.import_id,g.row_no,i.sha256,g.occurred_at_utc,
               g.status,g.body_bytes_sent,g.request_id,g.observed_ip,g.method,g.action,g.object_id
               FROM gateway g JOIN imports i ON g.import_id=i.id WHERE g.id IN ({marks})""",
            *batch,
        )
        lookup.update({r["id"]: r for r in rows})
    for event in events:
        for link in event["gateway"]:
            t = datetime.fromisoformat(event["occurred_at_utc"])
            link["requests"] = []
            for num in link.pop("ids"):
                row = lookup[num]
                delta = datetime.fromisoformat(row["occurred_at_utc"]) - t
                link["requests"].append(
                    dict(
                        row,
                        delta_seconds=delta.total_seconds(),
                        note=response_note(row["status"]),
                    )
                )
    return events
