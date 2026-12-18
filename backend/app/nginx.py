"""Parse offline access logs. Never expose query strings, cookies or arbitrary paths."""

import json
import re
from datetime import UTC, datetime
from functools import lru_cache
from operator import itemgetter

from .ingest import canonical_address, digest, request_id
from .streaming import DEFAULT_RECORDS, lines, occurrence_counter

COMBINED = re.compile(
    r"(?P<remote_addr>\S+) \S+ \S+ \[(?P<time_local>[^]]+)\] "
    r'"(?P<request_method>[A-Z]+) (?P<uri>[^ "]+) HTTP/[\d.]+" '
    r'(?P<status>\d{3}) (?P<body_bytes_sent>\d+)(?: "[^"]*" "[^"]*")?'
)
MONTHS = [
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
]
VIDEO = re.compile(r"/api/videos/([A-Za-z0-9._-]{1,128})/(download|verify)")


def route(method, uri):
    if method == "POST" and uri == "/api/auth/login":
        return "LOGIN", ""
    match = VIDEO.fullmatch(uri)
    if match and (method, match[2]) in {("GET", "download"), ("POST", "verify")}:
        return match[2].upper(), match[1]
    return "OTHER", ""


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("JSON 字段重复")
    return fields


_decode_json = json.JSONDecoder(object_pairs_hook=unique_fields).decode


def decode(line, parse_address=canonical_address):
    if line.startswith("{"):
        fields = _decode_json(line)
        raw = fields["time_iso8601"]
        if not isinstance(raw, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
            raw,
        ):
            raise ValueError("需要含偏移量的 ISO 时间")
        moment = datetime.fromisoformat(raw)
    else:
        match = COMBINED.fullmatch(line)
        if not match:
            raise ValueError("需要 Nginx JSON 或 combined 格式")
        fields = match.groupdict()
        raw = fields["time_local"]
        month = MONTHS.index(raw[3:6]) + 1
        moment = datetime.strptime(
            f"{raw[:3]}{month:02}{raw[6:]}", "%d/%m/%Y:%H:%M:%S %z"
        )
    method, uri = fields["request_method"], fields["uri"]
    if (
        not isinstance(method, str)
        or not re.fullmatch("[A-Z]{1,16}", method)
        or not isinstance(uri, str)
        or not uri.startswith("/")
    ):
        raise ValueError("请求方法或 URI 无效")
    action, obj = route(method, uri.partition("?")[0])
    status, size = str(fields["status"]), str(fields["body_bytes_sent"])
    if (
        not re.fullmatch("[1-5][0-9]{2}", status)
        or not re.fullmatch("[0-9]{1,19}", size)
        or int(size) > 2**63 - 1
    ):
        raise ValueError("响应状态或字节数无效")
    addr = fields["remote_addr"]
    if not isinstance(addr, str) or "%" in addr:
        raise ValueError("来源地址无效")
    return {
        "occurred_at_utc": moment.astimezone(UTC).isoformat(timespec="microseconds"),
        "observed_ip": parse_address(addr),
        "method": method,
        "action": action,
        "object_id": obj,
        "status": int(status),
        "body_bytes_sent": int(size),
        "request_id": request_id(fields.get("request_id")),
    }


def parse_access(stream, *, limit=DEFAULT_RECORDS):
    with occurrence_counter(limit > DEFAULT_RECORDS) as increment:
        yield from _parse_access(lines(stream, limit), increment)


def _parse_access(stream, increment):
    # Preserve indistinguishable requests within one export. The same exact
    # physical line and occurrence in overlapping exports share a record.
    parse_address = lru_cache(maxsize=4096)(canonical_address)
    for no, line in enumerate(stream, 1):
        if len(line) > 16384:
            yield no, None, "单行超过 16 KiB"
            continue
        try:
            raw = line.decode("utf-8-sig").rstrip("\r\n")
            record = decode(raw.strip(), parse_address)
            key = digest(raw)
            record["identity"] = digest([key, increment(key)])
            yield no, record, ""
        except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
            yield (
                no,
                None,
                "Nginx 行无效，请检查格式、时区、地址、请求 ID、状态码和字节数",
            )


def save_access(db, batch, source, block):
    valid = [
        dict(row, source=source, import_id=batch, row_no=no)
        for no, row, _ in block
        if row
    ]
    found = {}
    if valid:
        columns = "source,identity,import_id,row_no,occurred_at_utc,observed_ip,method,action,object_id,request_id,status,body_bytes_sent"
        db.insert_many(
            "gateway",
            columns,
            map(itemgetter(*columns.split(",")), valid),
            conflict="ON CONFLICT(source,identity) DO NOTHING",
        )
        ids = [r["identity"] for r in valid]
        marks = ",".join("?" for _ in ids)
        found = {
            key: (num, first)
            for key, num, first in db.run(
                f"SELECT identity,id,import_id FROM gateway WHERE source=? AND identity IN ({marks})",
                (source, *ids),
            )
        }
    refs = []
    for no, row, message in block:
        if row:
            num, first = found[row["identity"]]
            status = "added" if first == batch else "duplicates"
        else:
            num, status = None, "rejected"
        refs.append((batch, no, num, status, message))
    db.insert_many(
        "import_rows",
        "import_id,row_no,gateway_id,status,reason",
        refs,
    )
