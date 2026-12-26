"""Append verified audit segments to a dedicated mounted share, off the request path."""

import json
import logging
import os
import re
from contextlib import closing
from pathlib import Path
from threading import Event, Thread

from .db import now
from .ledger import GENESIS, IntegrityError, encoded

LIMIT = 1000
INTERVAL = 300
RETRY = 5
VOLUME = re.compile(r"[a-zA-Z0-9_.-]{1,64}")
NAME = re.compile(r"([0-9]{20})-([0-9]{20})\.jsonl")


def segment(ledger, archive, first, last, previous):
    # Materialize only one bounded segment. No active SQLite cursor during share I/O.
    rows = archive.execute(
        "SELECT id,payload,tag FROM records WHERE id BETWEEN ? AND ? ORDER BY id",
        (first, last),
    ).fetchall()
    if len(rows) != last - first + 1:
        raise IntegrityError("本地归档记录缺失")
    data = bytearray()
    for n, (rid, payload, tag) in enumerate(rows, first):
        row = (*json.loads(payload), tag)
        if ledger.validate(row, n, previous) != (rid, payload, tag):
            raise IntegrityError("本地归档校验失败")
        data.extend(encoded(row) + b"\n")
        previous = tag
    return data, previous


def compare(path, data):
    if path.is_symlink() or not path.is_file():
        raise IntegrityError("异机分段文件无效")
    with path.open("rb") as f:
        if f.read(len(data) + 1) != data:
            raise IntegrityError("异机分段与本地归档不一致")


def segments(directory):
    count = 0
    for path in sorted(p for p in directory.iterdir() if p.suffix.lower() == ".jsonl"):
        match = NAME.fullmatch(path.name)
        if not match or path.is_symlink() or not path.is_file():
            raise IntegrityError("异机分段文件无效")
        first, last = map(int, match.groups())
        if first != count + 1 or not first <= last <= count + LIMIT:
            raise IntegrityError("异机归档分段范围异常")
        yield path, first, last
        count = last


def verified_segments(ledger, directory, count, head):
    """Stream canonical authenticated records, requiring an independent checkpoint."""
    if count < 1:
        raise IntegrityError("请提供至少一条记录的可信校验点")
    previous = GENESIS
    n = 0
    for path, first, last in segments(directory):
        with path.open("rb") as f:
            for n in range(first, last + 1):
                line = f.readline(65536)
                row = json.loads(line)
                if (
                    not isinstance(row, list)
                    or len(row) != 7
                    or encoded(row) + b"\n" != line
                ):
                    raise IntegrityError(f"记录格式异常 #{n}")
                copy = ledger.validate(row, n, previous)
                previous = copy[-1]
                if n == count and previous != head:
                    raise IntegrityError("历史链尾与可信校验点不符")
                yield copy
            if f.read(1):
                raise IntegrityError("分段包含额外记录")
    if n < count:
        raise IntegrityError("归档短于可信校验点")


def check_mount(directory, volume_id=None):
    marker = directory / ".seclog-archive"
    if not directory.is_absolute() or not marker.is_file():
        raise OSError("Archive share unavailable")
    if marker.is_symlink() or directory.is_symlink():
        raise IntegrityError("挂载标记或归档目录不能为符号链接")
    if volume_id is not None:
        with marker.open("rb") as f:
            identity = f.read(67)
        if not VOLUME.fullmatch(volume_id) or identity not in (
            volume_id.encode(),
            (volume_id + "\n").encode(),
            (volume_id + "\r\n").encode(),
        ):
            raise IntegrityError("异机卷标识不匹配，请核对挂载和配置")


def copy_segments(ledger, archive, directory, count, previous, end, volume_id=None):
    while count < end:
        first, last = count + 1, min(end, count + LIMIT)
        data, previous = segment(ledger, archive, first, last, previous)
        check_mount(directory, volume_id)
        path = directory / f"{first:020}-{last:020}.jsonl"
        # Never replace an interrupted or conflicting segment on immutable media.
        with path.open("xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        compare(path, data)
        count = last
    return count


def confirm(archive, count):
    archive.execute(
        "INSERT INTO replica_head VALUES(1,?) ON CONFLICT(slot) DO UPDATE SET confirmed=excluded.confirmed",
        (count,),
    )


CREATE_HEAD = "CREATE TABLE IF NOT EXISTS replica_head(slot INTEGER PRIMARY KEY,confirmed INTEGER NOT NULL)"


def confirmed_count(archive):
    if not archive.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='replica_head'"
    ).fetchone():
        return 0
    return archive.execute(
        "SELECT coalesce(max(confirmed),0) FROM replica_head"
    ).fetchone()[0]


def replicate(ledger, directory, volume_id=None):
    """One database per share. Refuse a missing mount, diverging copies or truncation."""
    check_mount(directory, volume_id)
    with closing(ledger.open_archive()) as archive:
        archive.execute(CREATE_HEAD)
        confirmed = confirmed_count(archive)
        end = archive.execute("SELECT coalesce(max(id),0) FROM records").fetchone()[0]
        count, previous = 0, GENESIS
        for path, first, last in segments(directory):
            if last > end:
                raise IntegrityError("异机归档超出本地链尾")
            data, previous = segment(ledger, archive, first, last, previous)
            compare(path, data)
            count = last
        if count < confirmed:
            raise IntegrityError("已确认的异机归档被截断")
        count = copy_segments(
            ledger, archive, directory, count, previous, end, volume_id
        )
        check_mount(directory, volume_id)
        if count > confirmed:
            with archive:
                confirm(archive, count)
        return count


class Replica:
    def __init__(self, ledger, directory, volume_id=None):
        self.volume_id = volume_id
        self.ledger = ledger
        self.directory = Path(directory) if directory else None
        count = 0
        if directory:
            with closing(ledger.open_archive(read_only=True)) as archive:
                count = confirmed_count(archive)
        self.status = {
            "enabled": bool(directory),
            "pinned": volume_id is not None,
            "failures": 0,
            "retry_seconds": None,
            "blocked": False,
            "running": False,
            "count": count,
            "checked": None,
            "error": None,
        }
        self.wake = Event()
        self.stop = Event()
        self.thread = Thread(target=self.run, daemon=True, name="audit-replica")

    def start(self):
        if self.directory:
            self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.thread.is_alive():
            self.thread.join(timeout=2)

    def synchronize(self):
        self.status = {**self.status, "running": True, "retry_seconds": None}
        try:
            count = replicate(self.ledger, self.directory, self.volume_id)
        except Exception as exc:
            logging.getLogger(__name__).error(
                "异机审计归档失败 (%s)", type(exc).__name__
            )
            failures = self.status["failures"] + 1
            # Only retry transient I/O failures. Preserve conflicting media
            # for inspection and require an explicit wake after correction.
            blocked = not isinstance(exc, OSError)
            delay = (
                None if blocked else min(INTERVAL, RETRY * 2 ** min(failures - 1, 6))
            )
            self.status = {
                **self.status,
                "running": False,
                "blocked": blocked,
                "failures": failures,
                "retry_seconds": delay,
                "error": str(exc)
                if isinstance(exc, IntegrityError)
                else "归档不可用，请检查挂载、权限和本地归档",
            }
            return delay
        self.status = {
            **self.status,
            "running": False,
            "count": count,
            "checked": now(),
            "error": None,
            "failures": 0,
            "blocked": False,
        }
        return INTERVAL

    def run(self):
        while True:
            self.wake.clear()
            if self.stop.is_set():
                return
            delay = self.synchronize()
            self.wake.wait(delay)
