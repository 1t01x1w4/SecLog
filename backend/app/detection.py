"""输入仅含同一来源。按事件时间排序，等时按 ID 稳定展示。"""

from bisect import bisect_right
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import groupby
from operator import itemgetter

from .peers import eligible, usable_address

VERSION = "1.0"
RULES = {
    "R01": (
        "登录失败集中",
        "{minutes} 分钟内同 IP 至少 {threshold} 次登录失败。成功登录仅作上下文，不能据此认定身份。",
        "中",
    ),
    "R02": (
        "多对象下载请求",
        "{minutes} 分钟内同账号请求至少 {threshold} 个不同对象。需核实授权和传输结束记录。",
        "高",
    ),
    "R03": (
        "文件完整性异常",
        "每条 VERIFY FAIL 单独提示。需核实文件版本与存储变更。",
        "中",
    ),
    "R04": (
        "SSH 认证失败集中",
        "同一主机、同一来源 IP 在 {minutes} 分钟内至少 {threshold} 次 SSH 认证失败。触发后 10 分钟的成功认证只作上下文，需核对账号与授权。",
        "中",
    ),
    "R05": (
        "Windows 网络登录失败集中",
        "同一计算机、同一来源 IP 和同一登录类型（3 或 10），{minutes} 分钟内至少 {threshold} 条 4625。触发后 10 分钟的 4624 仅作上下文。",
        "中",
    ),
}


def classify(event, address=usable_address):
    """Return the one independent rule group and optional cross-source address."""
    ip = event["observed_ip"]
    peer = address(ip) if eligible(event) else None
    if event["kind"] == "windows":
        if peer:
            return "R05", f"{event['host']} / {ip} / 类型 {event['logon_type']}", peer
    elif event["kind"] == "linux":
        return "R04", f"{event['host']} / {ip}", peer
    elif event["action"] == "LOGIN" and ip and event["outcome"] in ("FAIL", "SUCCESS"):
        return "R01", ip, peer
    elif (
        event["action"] == "DOWNLOAD"
        and event["outcome"] == "SUCCESS"
        and event["actor_id"]
        and event["object_id"]
    ):
        return "R02", event["actor_id"], peer
    elif event["action"] == "VERIFY" and event["outcome"] == "FAIL":
        return "R03", event["source_event_id"], peer
    return "", "", peer


def spans(rows, settings=None):
    """Ordered (rule, group, timestamp, source ID, object) rows, without context.

    The K most recent distinct objects suffice for the threshold decision:
    older objects expire before those K. Retrieve all evidence separately, so
    repeated requests and very long runs don't accumulate in Python.
    """
    for (rule, group), items in groupby(rows, key=lambda r: (r[0], r[1])):
        if settings:
            config = settings[rule]
            if not config["enabled"]:
                continue
            threshold = config["threshold"]
            width = timedelta(minutes=config["minutes"])
        else:
            threshold = 3 if rule == "R02" else 5
            width = timedelta(minutes=10 if rule == "R02" else 5)
        recent = OrderedDict()
        active = last = None
        for _, _, stamp, eid, obj in items:
            if rule == "R03":
                yield rule, group, stamp, eid, "", stamp
                continue
            t = datetime.fromisoformat(stamp)
            lower = t - width
            while recent and next(iter(recent.values())) <= lower:
                recent.popitem(last=False)
            if len(recent) < threshold and active:
                yield (*active, last)
                active = None
            key = obj if rule == "R02" else eid
            recent[key] = t
            recent.move_to_end(key)
            if len(recent) > threshold:
                recent.popitem(last=False)
            if not active and len(recent) == threshold:
                active = (
                    rule,
                    group,
                    stamp,
                    eid,
                    lower.isoformat(timespec="microseconds"),
                )
            last = stamp
        if active:
            yield (*active, last)


@dataclass
class Hit:
    rule: str
    group: str
    trigger: dict
    evidence: list
    context: list


def detect(events):
    """In-memory adapter for small fixtures. The database path streams spans."""
    groups = {}
    lookup = {}
    rows = []
    for e in events:
        rule, group, _ = classify(e)
        if not rule:
            continue
        key = e["source_event_id"]
        lookup[key] = e
        groups.setdefault((rule, group), []).append(e)
        if rule in ("R02", "R03") or e["outcome"] == "FAIL":
            rows.append((rule, group, e["occurred_at_utc"], key, e["object_id"]))
    hits = []
    for members in groups.values():
        members.sort(key=itemgetter("occurred_at_utc", "source_event_id"))

    def between(members, start, end):
        key = itemgetter("occurred_at_utc")
        return members[
            bisect_right(members, start, key=key) : bisect_right(members, end, key=key)
        ]

    for rule, group, stamp, key, lower, end in spans(sorted(rows)):
        members = groups[rule, group]
        evidence = [
            e
            for e in between(members, lower, end)
            if (rule in ("R02", "R03") or e["outcome"] == "FAIL")
        ]
        context = []
        if rule not in ("R02", "R03"):
            until = (datetime.fromisoformat(stamp) + timedelta(minutes=10)).isoformat(
                timespec="microseconds"
            )
            context = [
                e for e in between(members, stamp, until) if e["outcome"] == "SUCCESS"
            ]
        hits.append(Hit(rule, group, lookup[key], evidence, context))
    return sorted(
        hits, key=lambda h: (h.trigger["occurred_at_utc"], h.trigger["source_event_id"])
    )
