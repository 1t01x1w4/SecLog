"""Bounded, independent SQLite writer on the benchmark's volume."""

import os
import sqlite3
from contextlib import closing
from time import perf_counter


def compete(path, rate, stop):
    # Cycle through a 32 MiB working set. Do not catch up after stalls.
    blocks = [os.urandom(2**20) for _ in range(3)]
    count = 0
    longest = 0.0
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE pressure(id INTEGER PRIMARY KEY, payload BLOB)")
        start = perf_counter()
        while not stop.is_set():
            before = perf_counter()
            with db:
                db.execute(
                    """INSERT INTO pressure VALUES (?,?)
                       ON CONFLICT(id) DO UPDATE SET payload=excluded.payload""",
                    (count % 32, blocks[count % 3]),
                )
            count += 1
            duration = perf_counter() - before
            longest = max(longest, duration)
            stop.wait(max(0, 1 / rate - duration))
        elapsed = perf_counter() - start
        assert count and db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    return {
        "target_mib_s": rate,
        "payload_mib": count,
        "payload_mib_s": round(count / elapsed, 2),
        "max_commit_ms": round(longest * 1000, 2),
    }
