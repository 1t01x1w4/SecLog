"""CSV 契约。只接受单物理行记录，防止坏引号吞掉后续证据。"""

import csv
import hashlib
import json
import re
from datetime import UTC, datetime
from functools import lru_cache
from ipaddress import ip_address
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .streaming import DEFAULT_RECORDS, lines

HEADER = [
    "id",
    "created_at",
    "uuid",
    "action",
    "result",
    "target_id",
    "ip",
    "user_agent",
    "detail",
]
MAX_SIZE = 20 * 1024**2


_encode = json.JSONEncoder(ensure_ascii=False).encode


def digest(value):
    return hashlib.sha256(_encode(value).encode()).hexdigest()


def canonical_address(raw):
    return str(ip_address(raw))


def zone(name):
    if not re.fullmatch(r"[a-zA-Z0-9_+\-/]{1,64}", name):
        raise ValueError("时区名称无效")
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("时区无效，请指定 IANA 时区") from None


def utc(raw, tz):
    try:
        local = datetime.fromisoformat(raw)
        if (
            not re.fullmatch(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:\.\d{1,6})?", raw)
            or not 3 <= local.year <= 9997
        ):
            raise ValueError
        instants = set()
        for fold in (0, 1):
            moment = local.replace(tzinfo=tz, fold=fold).astimezone(UTC)
            if moment.astimezone(tz).replace(tzinfo=None) == local:
                instants.add(moment)
        if len(instants) != 1:
            raise ValueError
        return instants.pop().isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        raise ValueError("时间无效、存在歧义或含时区") from None


def request_id(value):
    if value in (None, "", "-"):
        return ""
    if not isinstance(value, str) or not re.fullmatch("[A-Za-z0-9_.:-]{1,128}", value):
        raise ValueError("请求 ID 无效")
    return value


def normalize(row, tz, rid="", *, convert_time=utc, parse_address=canonical_address):
    if len(row) != len(HEADER):
        raise ValueError("列数错误")
    if any(
        len(v) > limit or "\x00" in v
        for v, limit in zip(
            row, [128, 40, 128, 48, 32, 128, 64, 1024, 2048], strict=False
        )
    ):
        raise ValueError("字段过长或含空字符")
    eid, raw, actor, action, result, obj, ip, _, _ = row
    if not eid.strip() or not all(
        re.fullmatch("[a-zA-Z0-9_-]+", v) for v in (action, result)
    ):
        raise ValueError("事件 ID、动作或结果缺失或格式错误")
    try:
        address = parse_address(ip) if ip else ""
    except ValueError:
        raise ValueError("IP 地址无效") from None
    return {
        "source_event_id": eid,
        "kind": "audit",
        "host": "",
        "auth_method": "",
        "remote_port": None,
        "invalid_user": 0,
        "observed_local": raw,
        "occurred_at_utc": convert_time(raw, tz),
        "actor_id": actor if actor.strip() else "",
        "object_id": obj if obj.strip() else "",
        "action": action.upper(),
        "outcome": result.upper(),
        "raw_action": action,
        "raw_result": result,
        "observed_ip": address,
        "request_id": rid,
        "content_hash": digest([*row, rid] if rid else row),
    }


def parse(stream, timezone, *, limit=DEFAULT_RECORDS):
    tz = zone(timezone)
    # Scope caches to this file, including the zone in the time key.
    convert_time = lru_cache(maxsize=4096)(utc)
    parse_address = lru_cache(maxsize=4096)(canonical_address)
    try:
        header = next(
            csv.reader([stream.readline(4096).decode("utf-8-sig")], strict=True)
        )
        if header not in (HEADER, [*HEADER, "request_id"]):
            raise ValueError
    except (ValueError, csv.Error):
        raise ValueError("需要 UTF-8 CSV，表头须与示例一致") from None
    for no, line in enumerate(lines(stream, limit), 2):
        try:
            if len(line) > 16384:
                raise ValueError("单行超过 16 KiB")
            row = next(csv.reader([line.decode("utf-8")], strict=True))
            if len(row) != len(header):
                raise ValueError("列数错误")
            rid = request_id(row.pop()) if len(header) > len(HEADER) else ""
            yield (
                no,
                normalize(
                    row, tz, rid, convert_time=convert_time, parse_address=parse_address
                ),
                "",
            )
        except (UnicodeDecodeError, csv.Error):
            yield no, None, "UTF-8 或 CSV 格式错误"
        except ValueError as exc:
            yield no, None, str(exc)
