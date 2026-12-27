"""Disposable four-source background job with concurrent read and audited write probes."""

import argparse
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter

from app.access import Credentials, add_user, audit
from app.db import database, transaction
from app.jobs import run_job
from benchmark import peak_memory
from scale import checksum, load, measure


def sample(engine, barrier):
    barrier.wait(timeout=30)
    start = perf_counter()
    with transaction(engine, True) as db:
        entered = perf_counter()
        audit(db, "bench", "并发写入")
    end = perf_counter()
    return (
        (entered - start) * 1000,
        (db.committed_at - entered) * 1000,
        (end - db.committed_at) * 1000,
        (end - start) * 1000,
    )


def percentiles(values):
    ordered = sorted(values)
    return {
        key: round(ordered[ceil(len(ordered) * fraction) - 1], 2) if ordered else None
        for key, fraction in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99), ("max", 1))
    }


STAGES = ("begin", "primary", "archive_and_close", "total")


def summarize(samples):
    return {key: percentiles(row[i] for row in samples) for i, key in enumerate(STAGES)}


def probe(engine, writers):
    with transaction(engine, True) as db:
        initial = db.run(
            "SELECT count(*) FROM audit_log WHERE action='并发写入'"
        ).scalar()
        num = db.insert(
            "INSERT INTO jobs(source,full,actor,state,created) VALUES('scale',0,'bench','queued','bench')"
        )
    reads, samples = [], []
    publishing = []
    barrier = Barrier(writers)

    def execute():
        start = perf_counter()
        run_job(engine, num)
        return perf_counter() - start

    with (
        ThreadPoolExecutor(max_workers=1) as pool,
        ThreadPoolExecutor(max_workers=writers) as clients,
    ):
        task = pool.submit(execute)
        while not task.done():
            try:
                task.result(timeout=0.15)
                break
            except TimeoutError:
                pass
            tick = perf_counter()
            with transaction(engine) as db:
                state = db.one("SELECT state FROM jobs WHERE id=?", num)["state"]
                active = db.run("SELECT 1 FROM publication WHERE published=0").scalar()
            if state != "running":
                continue
            reads.append((perf_counter() - tick) * 1000)
            burst = [clients.submit(sample, engine, barrier) for _ in range(writers)]
            group = [request.result() for request in burst]
            samples.extend(group)
            if active:
                publishing.extend(group)
        elapsed = task.result()
    with transaction(engine) as db:
        row = db.one("SELECT * FROM jobs WHERE id=?", num)
    assert row["state"] == "done", row["error"]
    result = json.loads(row["result"])
    waits = [r[0] for r in samples]
    writes = [r[3] for r in samples]
    with engine.connect() as conn:
        assert conn.info["ledger"].check(conn)["valid"]
    with transaction(engine) as db:
        assert db.run(
            "SELECT count(*) FROM audit_log WHERE action='并发写入'"
        ).scalar() == initial + len(samples)

    publication = summarize(publishing)
    slowest = max(publishing, key=lambda row: row[3], default=())
    return {
        "seconds": round(elapsed, 3),
        "mode": result["mode"],
        "scanned": result["scanned"],
        "write_ms": result.get("write_ms", 0),
        "writers": writers,
        "latency_ms": summarize(samples),
        "publication_probes": len(publishing),
        "publication_ms": publication["total"],
        "publication_stages_ms": publication,
        "slowest_publication_ms": {
            key: round(value, 2) for key, value in zip(STAGES, slowest, strict=False)
        },
        "probes": len(writes),
        "writes_under_100ms": sum(v < 100 for v in writes),
        "max_read_ms": round(max(reads, default=0), 2),
        "max_begin_ms": round(max(waits, default=0), 2),
        "max_write_ms": round(max(writes, default=0), 2),
        "peak_mib": round(peak_memory(), 2),
    }


def run(size, extra, writers=1):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        engine = database(root)
        try:
            with transaction(engine, True) as db:
                add_user(
                    db,
                    Credentials(name="bench", password=secrets.token_urlsafe()),
                    "analyst",
                )
            result = {
                "size": size,
                "extra": extra,
                "import_s": load(engine, root, 0, size),
            }
            result["initial"] = probe(engine, writers)
            result["delta_s"] = load(engine, root, size, extra)
            result["append"] = probe(engine, writers)
            # Every synthetic R02 group has exactly three distinct downloads.
            # Check that local-to-global ID translation preserved the actual references.
            with transaction(engine) as db:
                bad = db.run("""SELECT a.id FROM alerts a
                    LEFT JOIN alert_events ae ON ae.alert_id=a.id
                    LEFT JOIN events e ON e.id=ae.event_id
                    WHERE a.current=1 AND a.rule='R02' GROUP BY a.id
                    HAVING count(e.id)<>3 OR min(e.actor_id=a.group_key)<>1
                       OR min(e.correlation IS ae.correlation AND e.peers IS ae.peers)<>1
                    LIMIT 1""").first()
                assert bad is None, bad
                assert not db.run("PRAGMA foreign_key_check").first()
            before = checksum(engine)
            result["unchanged"] = probe(engine, writers)
            full = measure(engine, size + extra, full=True)
            assert (
                before == checksum(engine) and full["added"] == full["superseded"] == 0
            )
            result["verified"] = True
            return result
        finally:
            engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, default=100000)
    parser.add_argument("--extra", type=int, default=1000)
    parser.add_argument("--writers", type=int, default=1, choices=range(1, 13))
    args = parser.parse_args()
    if any(v < 10 or v % 10 for v in (args.size, args.extra)):
        parser.error("Record counts must be positive multiples of 10")
    print(json.dumps(run(args.size, args.extra, args.writers), indent=2))
