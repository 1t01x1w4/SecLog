"""Four-source scale check. Each sample runs in its own disposable SQLite database."""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from app.batches import analyze, import_file
from app.db import database, transaction
from benchmark import mixed_sample, peak_memory


def load(engine, root, offset, n):
    elapsed = 0
    for start in range(offset, offset + n, 100000):
        files = mixed_sample(root, min(100000, offset + n - start), start)
        tick = perf_counter()
        for kind, path in files.items():
            with path.open("rb") as f:
                batch = import_file(engine, root, f, "scale", "UTC", kind)
                assert batch["added"] and not any(
                    batch[k] for k in ("duplicates", "conflicts", "ignored", "rejected")
                )
        elapsed += perf_counter() - tick
    return round(elapsed, 3)


def measure(engine, n, **options):
    tick = perf_counter()
    with transaction(engine, True) as db:
        result = analyze(db, "scale", **options)
    result.update(
        seconds=round(perf_counter() - tick, 3), peak_mib=round(peak_memory(), 2)
    )
    assert result["counts"]["R02"] == n // 10
    assert result["correlations"]["matched"] == 3 * n // 10
    assert result["events_with_peers"] == 7 * n // 10
    return result


def checksum(engine):
    """Include every projection, even when the event does not trigger an alert."""
    h = hashlib.sha256()
    with transaction(engine) as db:
        for query in (
            "SELECT id,correlation,peers FROM events ORDER BY id",
            "SELECT fingerprint,snapshot FROM public_alerts WHERE current=1 ORDER BY fingerprint",
        ):
            for row in db.run(query):
                h.update(json.dumps(tuple(row), ensure_ascii=False).encode())
                h.update(b"\n")
    return h.hexdigest()


def run(size, extra, baseline):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        engine = database(root)
        try:
            data = {
                "records": size,
                "extra": extra,
                "import_s": load(engine, root, 0, size),
            }
            data["initial"] = measure(engine, size)
            print("Initial pass complete", data["initial"], file=sys.stderr, flush=True)
            data["delta_import_s"] = load(engine, root, size, extra)
            data["append"] = measure(engine, size + extra)
            print("Append complete", data["append"], file=sys.stderr, flush=True)
            data["checksum"] = checksum(engine)
            if not baseline:
                data["unchanged"] = measure(engine, size + extra)
                data["rebuild"] = measure(engine, size + extra, full=True)
                assert data["checksum"] == checksum(engine)
                for key in ("unchanged", "rebuild"):
                    assert data[key]["added"] == data[key]["superseded"] == 0
            return data
        finally:
            engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, default=1000000)
    parser.add_argument("--extra", type=int, default=1000)
    parser.add_argument(
        "--baseline", action="store_true", help="Skip the extra verification passes"
    )
    args = parser.parse_args()
    if any(v < 10 or v % 10 for v in (args.size, args.extra)):
        parser.error("Record counts must be positive multiples of 10")
    print(json.dumps(run(args.size, args.extra, args.baseline), indent=2))
