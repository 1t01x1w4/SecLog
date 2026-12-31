"""Sustained case edits and reads across successive four-source generations."""

import argparse
import json
import secrets
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter

import psutil

from app.access import Credentials, add_user, audit
from app.cases import Create, Entry, append, create, history
from app.db import database, now, transaction
from app.generations import building
from app.history import Search
from app.jobs import run_job
from app.operations import Settings, update_rule
from app.policy import policies
from benchmark import peak_memory
from disk_probe import compete
from report_probe import report_loop
from scale import load


class Timings:
    """Tenth-millisecond bins avoid retaining a sample for every request."""

    def __init__(self):
        self.bins = Counter()
        self.maximum = 0.0
        self.slow = 0
        self.stages = {}

    def add(self, elapsed, stages=None):
        ms = elapsed * 1000
        self.bins[round(ms, 1)] += 1
        self.slow += ms >= 1000
        if ms > self.maximum:
            self.maximum = ms
            self.stages = stages or {}

    def result(self):
        count = self.bins.total()
        metrics = {"count": count, "max_ms": round(self.maximum, 2)}
        if self.stages:
            metrics.update(at_least_1s=self.slow, slowest_ms=self.stages)
        remaining = count
        for ms, n in sorted(self.bins.items()):
            remaining -= n
            for p in (95, 99):
                if remaining * 100 <= count * (100 - p):
                    metrics.setdefault(f"p{p}_ms", ms)
        return metrics


def publish(engine, size, *, initial=False):
    with transaction(engine, True) as db:
        if not initial:
            # Change the rule version without changing the expected evidence.
            rule = policies(db)["R02"]
            update_rule(
                "R02",
                Settings(
                    version=rule["version"],
                    enabled=True,
                    threshold=3,
                    minutes=11 if rule["minutes"] == 10 else 10,
                ),
                db,
            )
            audit(db, "bench", "update_rule", db.target)
        job = db.insert(
            "INSERT INTO jobs(source,full,actor,state,created) VALUES('scale',1,'bench','queued',?)",
            now(),
        )
    run_job(engine, job)
    with transaction(engine) as db:
        row = db.one("SELECT state,result,error FROM jobs WHERE id=?", job)
        assert row["state"] == "done", row["error"]
        result = json.loads(row["result"])
        assert result["generation"] == job
        assert result["counts"]["R02"] == size // 10
        assert result["added"] == size // 10
        assert not db.run("SELECT 1 FROM publication").first()
    return job, result["max_batch_ms"], result


def prepare(root, engine, size):
    with transaction(engine, True) as db:
        add_user(
            db, Credentials(name="bench", password=secrets.token_urlsafe()), "admin"
        )
    load(engine, root, 0, size)
    publish(engine, size, initial=True)
    with transaction(engine, True) as db:
        db.actor, db.role = "bench", "admin"
        aid = db.run("SELECT min(id) FROM alerts WHERE rule='R02'").scalar()
        case = create(
            Create(
                author="bench",
                owner="bench",
                title="Soak",
                alert_ids=[aid],
                reason="test",
            ),
            db,
        )
        assert case["id"] == 1
        audit(db, "bench", "create")


def client_loop(engine, writer, stop):
    timings, publishing = Timings(), Timings()
    seq = 0
    try:
        while not stop.is_set():
            start = perf_counter()
            with transaction(engine, writer is not None) as db:
                db.actor, db.role = "bench", "admin"
                entered = perf_counter()
                active = building(db)
                if writer is None:
                    page = history(1, "entries", db, Search(size=10))
                    assert page["items"]
                    state = db.one("""SELECT j.state FROM analysis_state a
                        JOIN jobs j ON a.generation=j.id WHERE a.source='scale'""")
                    assert state["state"] == "done"
                else:
                    seq += 1
                    token = f"{writer}-{seq}"
                    case = append(
                        1, Entry(kind="笔记", author="bench", content=token), db
                    )
                    assert case["entries"][-1]["content"] == token
                    audit(db, "bench", "append", token)
            end = perf_counter()
            stages = None
            if writer is not None:
                stages = {
                    "queue": round(db.queue_seconds * 1000, 2),
                    "checkout_and_begin": round(
                        (entered - start - db.queue_seconds) * 1000, 2
                    ),
                    "statements": round(
                        (db.committed_at - entered - db.commit_seconds) * 1000, 2
                    ),
                    "commit": round(db.commit_seconds * 1000, 2),
                    "archive_and_close": round((end - db.committed_at) * 1000, 2),
                }
            timings.add(end - start, stages)
            if active:
                publishing.add(end - start, stages)
            stop.wait(0.04)
    finally:
        stop.set()
    return timings, publishing


def combine(pairs, pos):
    total = Timings()
    for pair in pairs:
        t = pair[pos]
        assert pair[0].bins
        total.bins.update(t.bins)
        total.slow += t.slow
        if t.maximum > total.maximum:
            total.maximum = t.maximum
            total.stages = t.stages
    return total.result()


def verify(engine, size, writes, job):
    with transaction(engine) as db:
        notes = db.run(
            "SELECT count(*),count(DISTINCT content) FROM case_entries WHERE kind='笔记'"
        ).one()
        assert tuple(notes) == (writes, writes)
        assert (
            db.run("SELECT count(*) FROM audit_log WHERE action='append'").scalar()
            == writes
        )
        assert not db.run("""SELECT content FROM case_entries WHERE kind='笔记'
                           EXCEPT SELECT target FROM audit_log WHERE action='append'""").first()
        assert (
            db.run(
                "SELECT generation FROM analysis_state WHERE source='scale'"
            ).scalar()
            == job
        )
        assert db.run("SELECT count(*) FROM jobs WHERE state='done'").scalar() == job
        assert (
            db.run(
                "SELECT count(*) FROM alerts WHERE current=1 AND rule='R02'"
            ).scalar()
            == size // 10
        )
        assert not db.run("PRAGMA foreign_key_check").first()
        assert db.run("PRAGMA integrity_check").scalar() == "ok"
    with engine.connect() as conn:
        result = conn.info["ledger"].check(conn)
        assert result["valid"] and result["count"] == writes + 2 * job
        return result["count"]


def exercise(
    root,
    engine,
    size,
    seconds,
    writers,
    readers,
    report_seconds,
    pin_report,
    disk_mib_s=0,
):
    prepare(root, engine, size)
    stop = Event()
    process = psutil.Process()
    wal = root / "seclog.db-wal"
    samples = []
    peak_wal = 0
    reports = None
    max_batch = {}
    checkpoints = Timings()
    longest_checkpoint = 0
    with ThreadPoolExecutor(max_workers=writers + readers + 2) as pool:
        if report_seconds:
            ready = Event()
            reports = pool.submit(
                report_loop, engine, report_seconds, ready, stop, pin_report
            )
            if not ready.wait(60):
                stop.set()
                raise TimeoutError("Report did not start")
        start = perf_counter()
        pressure = (
            pool.submit(compete, root / "competing.db", disk_mib_s, stop)
            if disk_mib_s
            else None
        )
        tasks = [
            pool.submit(client_loop, engine, i if i < writers else None, stop)
            for i in range(writers + readers)
        ]
        try:
            while True:
                job, batches, analysis = publish(engine, size)
                checkpoints.add(analysis["checkpoint_ms"] / 1000)
                longest_checkpoint = max(
                    longest_checkpoint, analysis["max_checkpoint_ms"]
                )
                elapsed = perf_counter() - start
                for table, duration in batches.items():
                    max_batch[table] = max(max_batch.get(table, 0), duration)
                wal_size = wal.stat().st_size if wal.exists() else 0
                peak_wal = max(peak_wal, wal_size)
                if (
                    not samples
                    or elapsed - samples[-1]["elapsed"] >= 60
                    or elapsed >= seconds
                ):
                    sample = {
                        "elapsed": round(elapsed, 2),
                        "generation": job,
                        "max_batch_ms": max_batch.copy(),
                        "rss_mib": round(process.memory_info().rss / 2**20, 2),
                        "wal_mib": round(wal_size / 2**20, 2),
                    }
                    samples.append(sample)
                    print(json.dumps(sample), file=sys.stderr, flush=True)
                if elapsed >= seconds or stop.is_set():
                    break
        finally:
            stop.set()
        pairs = [task.result() for task in tasks]
        disk = pressure.result() if pressure else None
        results = reports.result() if reports else None
        if results:
            assert results["overlapping_publications"] and results["overlapping_edits"]
    assert elapsed >= seconds
    with engine.connect() as conn:
        busy, frames, saved = conn.exec_driver_sql(
            "PRAGMA wal_checkpoint(PASSIVE)"
        ).one()
        assert not busy and frames == saved
    writes = combine(pairs[:writers], 0)
    count = verify(engine, size, writes["count"], job)
    return {
        "size": size,
        "seconds": round(elapsed, 2),
        "writers": writers,
        "readers": readers,
        "publications": job - 1,
        "publications_per_minute": round((job - 1) * 60 / elapsed, 2),
        "competing_db": disk,
        "checkpoint_per_generation": checkpoints.result(),
        "longest_checkpoint_ms": longest_checkpoint,
        "max_batch_ms": max_batch,
        "writes": writes,
        "publication_writes": combine(pairs[:writers], 1),
        "reads": combine(pairs[writers:], 0),
        "audit_count": count,
        "peak_mib": round(peak_memory(), 2),
        "samples": samples,
        "max_sampled_wal_mib": round(peak_wal / 2**20, 2),
        "report_seconds": report_seconds,
        "reports": results,
        "verified": True,
    }


def run(
    size, seconds, writers, readers, report_seconds=0, pin_report=False, disk_mib_s=0
):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        engine = database(root)
        try:
            return exercise(
                root,
                engine,
                size,
                seconds,
                writers,
                readers,
                report_seconds,
                pin_report,
                disk_mib_s,
            )
        finally:
            engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, default=50000)
    parser.add_argument("--seconds", type=int, default=600)
    parser.add_argument("--writers", type=int, default=8)
    parser.add_argument("--readers", type=int, default=3)
    parser.add_argument(
        "--report-seconds",
        type=int,
        default=0,
        help="Pause each streamed report after its first chunk (0 disables)",
    )
    parser.add_argument(
        "--pin-report",
        action="store_true",
        help="Control: retain the read snapshot while the client pauses",
    )
    parser.add_argument(
        "--disk-mib-s",
        type=int,
        default=0,
        help="Competing SQLite payload MiB/s (0 disables)",
    )
    args = parser.parse_args()
    if not 0 <= args.disk_mib_s <= 64:
        parser.error("Competing write rate must be between 0 and 64 MiB/s")
    if args.pin_report and not args.report_seconds:
        parser.error("--pin-report requires --report-seconds")
    if not 0 <= args.report_seconds <= args.seconds:
        parser.error("Report delay must be between 0 and the test duration")
    if args.seconds < 1 or args.size < 10 or args.size % 10:
        parser.error("Positive duration and a positive multiple of 10 records required")
    if min(args.writers, args.readers) < 1 or args.writers + args.readers > 12:
        parser.error("Use at least one reader and writer, 12 clients maximum")
    print(json.dumps(run(**vars(args)), indent=2))
