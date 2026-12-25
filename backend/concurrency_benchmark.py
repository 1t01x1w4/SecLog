"""Disposable four-source background job with concurrent read and audited write probes."""

import argparse
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from app.access import Credentials, add_user, audit
from app.db import database, transaction
from app.jobs import run_job
from benchmark import peak_memory
from scale import checksum, load, measure


def probe(engine):
    with transaction(engine, True) as db:
        num = db.insert(
            "INSERT INTO jobs(source,full,actor,state,created) VALUES('scale',0,'bench','queued','bench')"
        )
    reads, writes, waits = [], [], []

    def execute():
        start = perf_counter()
        run_job(engine, num)
        return perf_counter() - start

    with ThreadPoolExecutor(max_workers=1) as pool:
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
            if state != "running":
                continue
            reads.append((perf_counter() - tick) * 1000)
            tick = perf_counter()
            with transaction(engine, True) as db:
                waits.append((perf_counter() - tick) * 1000)
                audit(db, "bench", "并发写入")
            writes.append((perf_counter() - tick) * 1000)
        elapsed = task.result()
    with transaction(engine) as db:
        row = db.one("SELECT * FROM jobs WHERE id=?", num)
    assert row["state"] == "done", row["error"]
    result = json.loads(row["result"])
    return {
        "seconds": round(elapsed, 3),
        "mode": result["mode"],
        "scanned": result["scanned"],
        "write_ms": result.get("write_ms", 0),
        "probes": len(writes),
        "writes_under_100ms": sum(v < 100 for v in writes),
        "max_read_ms": round(max(reads, default=0), 2),
        "max_begin_ms": round(max(waits, default=0), 2),
        "max_write_ms": round(max(writes, default=0), 2),
        "peak_mib": round(peak_memory(), 2),
    }


def run(size, extra):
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
            result["initial"] = probe(engine)
            result["delta_s"] = load(engine, root, size, extra)
            result["append"] = probe(engine)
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
            result["unchanged"] = probe(engine)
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
    args = parser.parse_args()
    if any(v < 10 or v % 10 for v in (args.size, args.extra)):
        parser.error("Record counts must be positive multiples of 10")
    print(json.dumps(run(args.size, args.extra), indent=2))
