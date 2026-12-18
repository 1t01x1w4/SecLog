"""Limits for offline imports. Large mode is exposed only by the local CLI."""

import sqlite3
from collections import Counter
from contextlib import closing, contextmanager

DEFAULT_RECORDS = 200_000
LARGE_RECORDS = 2_000_000
LARGE_BYTES = 512 * 1024**2
LINE_BYTES = 16384


def lines(stream, limit):
    """Keep one physical line number even when discarding an oversized tail."""
    count = 0
    while line := stream.readline(LINE_BYTES + 1):
        count += 1
        if count > limit:
            raise ValueError(f"单批最多 {limit // 10000} 万行")
        if len(line) > LINE_BYTES:
            part = line
            while part and not part.endswith(b"\n"):
                part = stream.readline(65536)
        yield line


@contextmanager
def occurrence_counter(large):
    """Keep repeated-line ordinals across blocks without an unbounded dict."""
    if not large:
        counts = Counter()

        def increment(key):
            counts[key] += 1
            return counts[key]

        yield increment
        return

    # Empty filename opens an auto-deleted temporary SQLite file. Store hashes only.
    with closing(sqlite3.connect("")) as conn:
        conn.execute("CREATE TABLE seen(hash BLOB PRIMARY KEY,n INTEGER) WITHOUT ROWID")

        def increment_disk(key):
            args = (bytes.fromhex(key),)
            conn.execute(
                "INSERT INTO seen VALUES(?,1) ON CONFLICT(hash) DO UPDATE SET n=n+1",
                args,
            )
            return conn.execute("SELECT n FROM seen WHERE hash=?", args).fetchone()[0]

        yield increment_disk
