"""Read sshd authentication decisions from offline syslog text."""

import re
from datetime import UTC, datetime
from functools import lru_cache

from .ingest import canonical_address, digest, utc, zone
from .streaming import DEFAULT_RECORDS, lines, occurrence_counter

MONTHS = (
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
)
PREFIX = re.compile(
    r"(?P<stamp>[A-Za-z]{3} +[0-9]{1,2} [0-9:]{8}|\S+) +"
    r"(?P<host>[a-zA-Z0-9._-]{1,253}) +(?P<service>[\w.-]+)(?:\[\d+\])?: +(?P<message>.*)"
)
AUTH = re.compile(
    r"(?P<decision>Failed|Accepted) (?P<method>password|publickey|keyboard-interactive(?:/pam)?|none) "
    r"for (?P<invalid>invalid user )?(?P<account>[^\s\x00-\x1f]{1,128}) "
    r"from (?P<addr>[0-9a-fA-F:.]+) port (?P<port>[0-9]{1,5})(?: ssh2(?:[: ].*)?)?"
)
OFFSET = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)"
)


class MissingYear(ValueError):
    """The whole batch needs an explicit calendar year."""


def timestamp(stamp, tz, year):
    if " " in stamp:
        if year is None:
            raise MissingYear("传统 syslog 缺少年份，请填写原日志年份后重新导入")
        month, day, clock = stamp.split()
        if month not in MONTHS:
            raise ValueError("月份无效")
        local = f"{year:04}-{MONTHS.index(month) + 1:02}-{int(day):02} {clock}"
        return local, utc(local, tz)
    if not OFFSET.fullmatch(stamp):
        raise ValueError("时间格式错误，需要含时区偏移的时间")
    try:
        moment = datetime.fromisoformat(stamp)
        if not 3 <= moment.year <= 9997:
            raise ValueError
        return moment.astimezone(tz).isoformat(sep=" "), moment.astimezone(
            UTC
        ).isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        raise ValueError("时间无效") from None


def read_decision(raw, tz, year, parse_address=canonical_address):
    prefix = PREFIX.fullmatch(raw)
    if not prefix:
        raise ValueError("无法识别 syslog 时间、主机或服务")
    message = prefix["message"]
    if prefix["service"] not in {"sshd", "sshd-session"} or not message.startswith(
        ("Accepted ", "Failed ")
    ):
        return None
    decision = AUTH.fullmatch(message)
    if not decision or decision["invalid"] and decision["decision"] == "Accepted":
        raise ValueError("不支持的 SSH 认证格式或结果异常")
    local, instant = timestamp(prefix["stamp"], tz, year)
    try:
        address = parse_address(decision["addr"])
    except ValueError:
        raise ValueError("SSH 来源地址无效") from None
    port = int(decision["port"])
    if not 1 <= port <= 65535:
        raise ValueError("SSH 来源端口无效")
    return {
        "kind": "linux",
        "host": prefix["host"].lower(),
        "action": "SSH_LOGIN",
        "raw_action": prefix["service"],
        "outcome": "SUCCESS" if decision["decision"] == "Accepted" else "FAIL",
        "raw_result": decision["decision"],
        "observed_local": local,
        "occurred_at_utc": instant,
        "observed_ip": address,
        "remote_port": port,
        "auth_method": decision["method"],
        "invalid_user": int(bool(decision["invalid"])),
        "actor_id": decision["account"],
        "object_id": "",
        "request_id": "",
    }


def parse_linux(stream, timezone, year, *, limit=DEFAULT_RECORDS):
    with occurrence_counter(limit > DEFAULT_RECORDS) as increment:
        yield from _parse_linux(lines(stream, limit), timezone, year, increment)


def _parse_linux(stream, timezone, year, increment):
    tz = zone(timezone)
    parse_address = lru_cache(maxsize=4096)(canonical_address)
    for no, line in enumerate(stream, 1):
        if len(line) > 16384:
            yield no, None, "单行超过 16 KiB"
            continue
        try:
            raw = line.decode("utf-8-sig").rstrip("\r\n")
            event = read_decision(raw, tz, year, parse_address)
            if event is None:
                yield no, None, None
                continue
            # Keep repeated identical messages within a file. Include the
            # resolved UTC instant so identical text in different years is distinct.
            fingerprint = digest([event["occurred_at_utc"], raw])
            event["source_event_id"] = (
                f"ssh-{fingerprint[:24]}-{increment(fingerprint)}"
            )
            event["content_hash"] = fingerprint
            yield no, event, ""
        except MissingYear:
            raise
        except UnicodeDecodeError:
            yield no, None, "需要 UTF-8 文本"
        except ValueError as exc:
            yield no, None, str(exc)
