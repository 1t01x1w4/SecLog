import hashlib
import re
from functools import lru_cache
from itertools import islice
from operator import itemgetter
from uuid import uuid4

from fastapi import HTTPException

from .access import audit, identity
from .analysis import analyze as analyze
from .bulk import deferred_indexes
from .db import now, transaction
from .detection import classify
from .ingest import MAX_SIZE, parse
from .linux_auth import parse_linux
from .nginx import parse_access, save_access
from .peers import usable_address
from .streaming import DEFAULT_RECORDS, LARGE_BYTES, LARGE_RECORDS
from .windows import parse_windows


def import_file(
    engine,
    root,
    stream,
    source,
    timezone,
    kind="audit",
    year=None,
    *,
    large=False,
    request=None,
    cli=False,
):
    max_bytes = LARGE_BYTES if large else MAX_SIZE
    limit = LARGE_RECORDS if large else DEFAULT_RECORDS
    if year is not None and (kind != "linux" or not 1000 <= year <= 9997):
        raise ValueError("年份仅用于 Linux 日志，请用四位年份")
    if kind not in {"audit", "nginx", "linux", "windows"}:
        raise ValueError("不支持的日志类型")
    nginx = kind == "nginx"
    if kind == "windows":
        timezone = "UTC"
    if nginx:
        timezone = "内嵌偏移"
    path = root / (uuid4().hex + (".csv" if kind == "audit" else ".log"))
    sha = hashlib.sha256()
    try:
        with path.open("xb") as dest:
            while chunk := stream.read(65536):
                if dest.tell() + len(chunk) > max_bytes:
                    raise ValueError(f"文件超过 {max_bytes // 1024**2} MiB")
                sha.update(chunk)
                dest.write(chunk)
        with transaction(engine, True) as db, path.open("rb") as data:
            actor_name = "[CLI]" if cli else None
            if request:
                actor = identity(db, request)
                if not actor or actor["role"] == "viewer":
                    raise HTTPException(403, "登录状态已变化")
                actor_name = actor["name"]
            previous = db.run(
                "SELECT timezone FROM imports WHERE source=? AND kind=? AND added>0 LIMIT 1",
                (source, kind),
            ).scalar()
            if not nginx and previous and previous != timezone:
                raise ValueError("同一来源的时区必须一致")
            batch = db.insert(
                "INSERT INTO imports(source,timezone,sha256,received_at,filename,kind,log_year) VALUES(?,?,?,?,?,?,?)",
                source,
                timezone,
                sha.hexdigest(),
                now(),
                path.name,
                kind,
                year,
            )
            if actor_name:
                audit(db, actor_name, "导入日志", f"#{batch} · {source} · {kind}")
            if nginx:
                records = parse_access(data, limit=limit)
            elif kind == "windows":
                records = parse_windows(data, limit=limit)
            elif kind == "linux":
                records = parse_linux(data, timezone, year, limit=limit)
            else:
                records = parse(data, timezone, limit=limit)
            address = lru_cache(maxsize=4096)(usable_address)
            with deferred_indexes(
                db, "gateway" if nginx else "events", path.stat().st_size
            ):
                while block := list(islice(records, 500)):
                    if nginx:
                        save_access(db, batch, source, block)
                    else:
                        save_rows(db, batch, source, block, address)
            counts = {
                r["status"]: r["n"]
                for r in db.rows(
                    "SELECT status,count(*) n FROM import_rows WHERE import_id=? GROUP BY status",
                    batch,
                )
            }
            if not counts:
                raise ValueError("文件没有记录")
            db.run(
                "UPDATE imports SET added=?,duplicates=?,rejected=?,conflicts=?,ignored=? WHERE id=?",
                (
                    *(
                        counts.get(k, 0)
                        for k in (
                            "added",
                            "duplicates",
                            "rejected",
                            "conflicts",
                            "ignored",
                        )
                    ),
                    batch,
                ),
            )
            return db.one(
                "SELECT id,source,kind,timezone,log_year,sha256,added,duplicates,rejected,conflicts,ignored FROM imports WHERE id=?",
                batch,
            )
    except Exception:
        path.unlink(missing_ok=True)
        raise


def verify_file(db, root, bid):
    batch = db.one("SELECT filename,sha256 FROM imports WHERE id=?", bid)
    name = batch["filename"]
    path = root / name
    if not re.fullmatch(r"[0-9a-f]{32}\.(csv|log)", name) or path.is_symlink():
        raise ValueError("副本路径无效")
    actual = None
    try:
        with path.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        return {"status": "unavailable", "expected": batch["sha256"], "actual": None}
    return {
        "status": "verified" if actual == batch["sha256"] else "changed",
        "expected": batch["sha256"],
        "actual": actual,
    }


EVENT_COLUMNS = (
    "source_event_id,observed_local,occurred_at_utc,actor_id,object_id,action,outcome,"
    "raw_action,raw_result,observed_ip,content_hash,request_id,kind,host,auth_method,remote_port,invalid_user"
)
WINDOWS_COLUMNS = "event_code,record_id,account_domain,logon_type,failure_status"
WINDOWS_KEYS = WINDOWS_COLUMNS.split(",")
event_fields = itemgetter(*EVENT_COLUMNS.split(","))


def save_rows(db, batch, source, block, address=usable_address):
    valid = [row for _, row, _ in block if row]
    refs = []
    existing = {}
    fresh = {}
    if valid:
        ids = tuple(row["source_event_id"] for row in valid)
        query = (
            "SELECT source_event_id,id,content_hash FROM events WHERE source=? AND source_event_id IN ("
            + ",".join("?" for _ in ids)
            + ")"
        )
        args = (source, *ids)
        existing = {key: (num, h) for key, num, h in db.run(query, args)}
        for row in valid:
            key = row["source_event_id"]
            if key not in existing:
                fresh.setdefault(key, row)
        if fresh:
            db.insert_many(
                "events",
                "source,"
                + EVENT_COLUMNS
                + ","
                + WINDOWS_COLUMNS
                + ",detector,rule_group,peer_ip",
                (
                    (
                        source,
                        *event_fields(row),
                        *map(row.get, WINDOWS_KEYS),
                        *classify(row, address),
                    )
                    for row in fresh.values()
                ),
            )
            existing.update({key: (num, h) for key, num, h in db.run(query, args)})
    for no, row, error in block:
        eid, status = None, "rejected"
        if error is None:
            status, error = "ignored", "非支持的认证事件，未参与检测"
        if row:
            key = row["source_event_id"]
            eid, h = existing[key]
            if h != row["content_hash"]:
                eid, status, error = (
                    None,
                    "conflicts",
                    "同源 ID 内容冲突，已保留先前事件",
                )
            else:
                status = "added" if fresh.pop(key, None) else "duplicates"
        refs.append((batch, no, eid, status, error))
    db.insert_many(
        "import_rows",
        "import_id,row_no,event_id,status,reason",
        refs,
    )
