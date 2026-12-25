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


def copy_segments(ledger, archive, directory, count, previous, end):
    while count < end:
        first, last = count + 1, min(end, count + LIMIT)
        data, previous = segment(ledger, archive, first, last, previous)
        if not (directory / ".seclog-archive").is_file():
            raise OSError("Archive share unavailable")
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


def replicate(ledger, directory):
    """One database per share. Refuse a missing mount, diverging copies or truncation."""
    if not directory.is_absolute() or not (directory / ".seclog-archive").is_file():
        raise OSError("Archive share unavailable")
    with closing(ledger.open_archive()) as archive:
        archive.execute(CREATE_HEAD)
        confirmed = archive.execute(
            "SELECT coalesce(max(confirmed),0) FROM replica_head"
        ).fetchone()[0]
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
        count = copy_segments(ledger, archive, directory, count, previous, end)
        if count > confirmed:
            with archive:
                confirm(archive, count)
        return count


class Replica:
    def __init__(self, ledger, directory):
        self.ledger = ledger
        self.directory = Path(directory) if directory else None
        self.status = {
            "enabled": bool(directory),
            "running": False,
            "count": 0,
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

    def run(self):
        while not self.stop.is_set():
            self.wake.clear()
            self.status = {**self.status, "running": True}
            try:
                count = replicate(self.ledger, self.directory)
                self.status = {
                    **self.status,
                    "running": False,
                    "count": count,
                    "checked": now(),
                    "error": None,
                }
            except Exception as exc:
                logging.getLogger(__name__).error(
                    "异机审计归档失败 (%s)", type(exc).__name__
                )
                message = (
                    str(exc)
                    if isinstance(exc, IntegrityError)
                    else "归档不可用，请检查挂载、权限和本地归档"
                )
                self.status = {**self.status, "running": False, "error": message}
            self.wake.wait(INTERVAL)
