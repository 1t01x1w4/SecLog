"""Bounded export storage. Reservations never wait on another download."""

import errno
import os
import shutil
import sqlite3
from collections import deque
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from tempfile import SpooledTemporaryFile, gettempdir
from threading import Lock
from typing import BinaryIO

MIB = 1024 * 1024
SEGMENT = 8 * MIB


class SpaceExhausted(OSError):
    pass


class ReportSpace:
    """One budget per server, including spools retained by slow clients."""

    def __init__(self, limit=2048 * MIB, reserve=256 * MIB):
        if limit < 32 * MIB or reserve < 0:
            raise ValueError(
                "Report space requires >=32 MiB and a nonnegative free-space reserve"
            )
        self.limit = limit
        self.reserve = reserve
        # The container puts SQLite scratch files on /data, not its tiny tmpfs.
        self.directory = os.environ.get("SQLITE_TMPDIR") or gettempdir()
        self.scratch_limit = limit // 4
        self.lock = Lock()
        self.used = self.peak = 0
        self.output = self.peak_output = 0

    @classmethod
    def from_env(cls):
        return cls(
            int(os.getenv("SECLOG_REPORT_TEMP_MIB", "2048")) * MIB,
            int(os.getenv("SECLOG_REPORT_RESERVE_MIB", "256")) * MIB,
        )

    def acquire(self, size, *, output=False):
        with self.lock:
            free = shutil.disk_usage(self.directory).free
            # Charge full reservations, including not-yet-written space.
            if self.used + size > min(self.limit, free - self.reserve):
                raise SpaceExhausted("报告临时空间不足")
            self.used += size
            self.peak = max(self.used, self.peak)
            if output:
                self.output += size
                self.peak_output = max(self.output, self.peak_output)

    def release(self, size, *, output=False):
        with self.lock:
            self.used -= size
            if output:
                self.output -= size

    @contextmanager
    def scratch(self):
        self.acquire(self.scratch_limit)
        try:
            with closing(sqlite3.connect("")) as db:
                page = db.execute("PRAGMA page_size").fetchone()[0]
                pages = self.scratch_limit // page
                db.execute(f"PRAGMA max_page_count={pages}")
                yield db
        except sqlite3.Error as exc:
            if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
                raise SpaceExhausted("报告统计临时库已满") from exc
            raise
        finally:
            self.release(self.scratch_limit)


@dataclass
class Segment:
    file: BinaryIO
    size: int = 0
    offset: int = 0
    reserved: bool = False


class OutputSpool:
    """Single producer and consumer, serialized by Transfer's condition."""

    def __init__(self, space, memory=MIB):
        self.space = space
        self.memory = memory
        self.parts = deque()
        self.closed = False

    def write(self, data):
        if self.closed:
            raise ValueError("Write to closed report")
        view = memoryview(data)
        while view:
            if not self.parts or self.parts[-1].size == SEGMENT:
                # The segment spans calls and is closed on consumption or cleanup.
                file = SpooledTemporaryFile(  # noqa: SIM115
                    max_size=self.memory, dir=self.space.directory
                )
                self.parts.append(Segment(file))
            part = self.parts[-1]
            size = min(len(view), SEGMENT - part.size)
            if not part.reserved and part.size + size > self.memory:
                self.space.acquire(SEGMENT, output=True)
                part.reserved = True
            try:
                part.file.seek(part.size)
                if part.file.write(view[:size]) != size:
                    raise OSError("Short report spool write")
            except OSError as exc:
                # Another process can consume the remaining space after admission.
                if exc.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
                    raise SpaceExhausted("报告临时空间不足") from exc
                raise
            part.size += size
            view = view[size:]

    def read(self, size):
        if not self.parts:
            return b""
        part = self.parts[0]
        part.file.seek(part.offset)
        data = part.file.read(min(size, part.size - part.offset))
        if not data:
            raise OSError("Short report spool read")
        part.offset += len(data)
        if part.offset == part.size:
            self._dispose(self.parts.popleft())
        return data

    def _dispose(self, part):
        try:
            part.file.close()
        finally:
            if part.reserved:
                self.space.release(SEGMENT, output=True)

    def close(self):
        self.closed = True
        # Attempt every close even when one underlying file fails to flush.
        with ExitStack() as cleanup:
            while self.parts:
                cleanup.callback(self._dispose, self.parts.popleft())
