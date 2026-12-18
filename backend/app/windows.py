"""Read exported Windows Security events only. Positions are 1-based record ordinals."""

import re
import zlib
from datetime import UTC, datetime
from ipaddress import ip_address

from defusedxml import ElementTree as XML
from defusedxml.common import DefusedXmlException
from evtx import PyEvtxParser

from .ingest import digest
from .streaming import DEFAULT_RECORDS

PROVIDER = "Microsoft-Windows-Security-Auditing"
MAGIC = b"ElfFile\x00"
MAX_XML = 128 * 1024
STAMP = re.compile(
    r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)"
)
NS = "{http://schemas.microsoft.com/win/2004/08/events/event}"


def tag(node):
    return node.tag.removeprefix(NS)


def xml_records(stream):
    depth = 0
    root = None
    count = 0
    for phase, node in XML.iterparse(stream, events=("start", "end"), forbid_dtd=True):
        if phase == "start":
            depth += 1
            count += 1
            if depth > 16 or count > 1024:
                raise ValueError("Windows XML 结构超过限制")
            if depth == 1:
                root = node
                if tag(node) not in ("Event", "Events"):
                    raise ValueError("需要 Event 或 Events 根节点")
            elif depth == 2 and tag(root) == "Events" and tag(node) != "Event":
                raise ValueError("Events 只能包含 Event")
            continue
        if tag(node) == "Event":
            if depth != (1 if node is root else 2) or (
                node is not root and tag(root) != "Events"
            ):
                raise ValueError("事件层级无效")
            yield node
            count = 0
            root.clear()
        depth -= 1


def check_header(stream):
    # EVTX may have unused space after the declared chunks. A short final
    # chunk can still yield readable records, so check before iteration.
    header = stream.read(128)
    size = stream.seek(0, 2)
    stream.seek(0)
    if len(header) != 128 or zlib.crc32(header[:120]) != int.from_bytes(
        header[124:], "little"
    ):
        raise ValueError("EVTX 文件头不完整或校验失败")
    offset = int.from_bytes(header[40:42], "little")
    chunks = int.from_bytes(header[42:46], "little")
    if offset != 4096 or size < offset + chunks * 65536:
        raise ValueError("EVTX 数据块不完整")


def binary_records(stream):
    check_header(stream)
    try:
        parser = PyEvtxParser(
            stream, number_of_threads=1, validate_checksums=True, indent=False
        )
        for item in parser.records():
            data = item["data"]
            if len(data) > MAX_XML:
                raise ValueError("EVTX 事件超过限制")
            yield XML.fromstring(data, forbid_dtd=True)
    except (
        RuntimeError,
        OSError,
        TypeError,
        KeyError,
        ValueError,
        OverflowError,
    ) as exc:
        raise ValueError("EVTX 解析或块校验失败，整批回滚") from exc


def children(element):
    fields = {tag(n): n for n in element}
    if len(fields) != len(element):
        raise ValueError("系统字段重复")
    return fields


def checked(value, limit=128):
    if len(value) > limit or not value.isprintable():
        raise ValueError("字段过长或含控制符")
    return "" if value == "-" else value


def number(text, maximum):
    if not re.fullmatch("[0-9]{1,20}", text) or int(text) > maximum:
        raise ValueError("数字字段无效")
    return int(text)


def normalize(node):
    if tag(node) != "Event":
        raise ValueError("根节点无效")
    parts = children(node)
    system = children(parts["System"])
    if (
        system["Channel"].text != "Security"
        or system["Provider"].attrib["Name"] != PROVIDER
    ):
        return None
    code = number(system["EventID"].text or "", 65535)
    if code not in (4624, 4625):
        return None
    host = checked(system["Computer"].text or "", 253).strip().lower()
    record = number(system["EventRecordID"].text or "", 2**64 - 1)
    if not host or not record:
        raise ValueError("缺少计算机或记录号")
    raw = system["TimeCreated"].attrib["SystemTime"]
    if not STAMP.fullmatch(raw):
        raise ValueError("SystemTime 需要明确时区")
    try:
        moment = datetime.fromisoformat(raw).astimezone(UTC)
        if not 3 <= moment.year <= 9997:
            raise ValueError
    except (ValueError, OverflowError):
        raise ValueError("时间无效") from None
    data = {}
    for field in parts["EventData"]:
        if tag(field) != "Data":
            continue
        name = field.attrib["Name"]
        if name in data:
            raise ValueError("事件字段重复")
        data[name] = field.text or ""
    account = checked(data["TargetUserName"])
    domain = checked(data.get("TargetDomainName", ""))
    method = checked(data.get("AuthenticationPackageName", ""), 64)
    logon = number(data["LogonType"], 65535)
    addr = checked(data.get("IpAddress", ""), 64)
    if addr:
        try:
            if "%" in addr:
                raise ValueError
            parsed = ip_address(addr)
            addr = str(getattr(parsed, "ipv4_mapped", None) or parsed)
        except ValueError:
            raise ValueError("来源地址无效") from None
    port = checked(data.get("IpPort", ""))
    status = checked(data.get("Status", ""), 16) if code == 4625 else ""
    if status and not re.fullmatch(r"0[xX][0-9a-fA-F]{1,8}|\d{1,10}", status):
        raise ValueError("失败状态码无效")
    event = {
        "kind": "windows",
        "host": host,
        "event_code": code,
        "record_id": str(record),
        "source_event_id": f"win-{digest(host)[:16]}-{record}",
        "observed_local": moment.isoformat(sep=" "),
        "occurred_at_utc": moment.isoformat(timespec="microseconds"),
        "actor_id": account,
        "account_domain": domain,
        "auth_method": method,
        "logon_type": logon,
        "failure_status": status,
        "action": "WIN_LOGON",
        "object_id": "",
        "outcome": "SUCCESS" if code == 4624 else "FAIL",
        "raw_action": str(code),
        "raw_result": status,
        "observed_ip": addr,
        "remote_port": number(port, 65535) if port else None,
        "invalid_user": 0,
        "request_id": "",
    }
    # Preserve changes to unindexed fields for collision detection without exposing them.
    fraction = re.search(r"\.(\d+)", raw)
    remainder = fraction[1][6:].rstrip("0") if fraction else ""
    event["content_hash"] = digest(
        [host, record, code, event["occurred_at_utc"], remainder, sorted(data.items())]
    )
    return event


def parse_windows(stream, *, limit=DEFAULT_RECORDS):
    head = stream.read(8)
    stream.seek(0)
    records = binary_records(stream) if head == MAGIC else xml_records(stream)
    try:
        for pos, node in enumerate(records, 1):
            if pos > limit:
                raise ValueError(f"单批最多 {limit // 10000} 万条事件")
            try:
                if sum(len(s) for s in node.itertext()) > MAX_XML:
                    raise ValueError("事件文本过长")
                event = normalize(node)
                yield pos, event, "" if event else None
            except KeyError:
                yield pos, None, "缺少 Windows 必填字段"
            except ValueError as exc:
                yield pos, None, str(exc)
    except (XML.ParseError, DefusedXmlException, UnicodeError, LookupError) as exc:
        raise ValueError("Windows XML 无效或含禁止的声明，整批回滚") from exc
