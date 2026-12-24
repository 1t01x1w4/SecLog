"""Exercise deep seeks and both export streams on one long, equal-time R02 alert."""

import argparse
import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from time import perf_counter
from zipfile import ZipFile

from app.batches import analyze, import_file
from app.book import PAGE_SIZE
from app.cases import Create, case_info, create, detail
from app.db import database, transaction
from app.ingest import HEADER
from app.reports import chunks
from app.streaming import LARGE_RECORDS
from benchmark import peak_memory


def sample_file(path, n):
    with path.open("w", encoding="utf8") as f:
        print(",".join(HEADER), file=f)
        for i in range(n):
            print(
                f"E{i:07},2026-11-01 10:00:00,bench-user,DOWNLOAD,SUCCESS,V-{i % 5},192.0.2.10,,",
                file=f,
            )


def measure_export(db, n, html):
    start = perf_counter()
    checksum = hashlib.sha256()
    length = count = blocks = 0
    carry = b""
    # Fixed-width event IDs let us verify every row, including split tokens,
    # without storing the million-row output or counting a trigger twice.
    pattern = re.compile(rb">(E[0-9]{7})<br>" if html else rb"\| (E[0-9]{7}) \|")
    width = len(b">E0000000<br>" if html else b"| E0000000 |")
    for block in chunks(db, case_info(db, 1), html=html):
        checksum.update(block)
        length += len(block)
        blocks += 1
        data = carry + block
        for match in pattern.finditer(data):
            assert match[1] == f"E{count:07}".encode(), (count, match[1])
            count += 1
        carry = data[1 - width :]
    assert count == n, (count, n)
    return {
        "seconds": perf_counter() - start,
        "bytes": length,
        "blocks": blocks,
        "rows": count,
        "sha256": checksum.hexdigest(),
    }


def measure_bundle(db, n):
    start = perf_counter()
    count = 0
    pages = (n + PAGE_SIZE - 1) // PAGE_SIZE
    with TemporaryFile() as file:
        for block in chunks(db, case_info(db, 1), paged=True):
            file.write(block)
        elapsed = perf_counter() - start
        length = file.tell()
        with ZipFile(file) as archive:
            assert len(archive.namelist()) == pages + 1
            index = archive.read("index.html")
            assert f"events-{pages}.html".encode() in index
            for num in range(1, pages + 1):
                page = archive.read(f"events-{num}.html")
                ids = re.findall(rb">(E[0-9]{7})<br>", page)
                assert len(ids) == min(PAGE_SIZE, n - count)
                for row in ids:
                    assert row == f"E{count:07}".encode()
                    count += 1
        assert count == n
    return {"seconds": elapsed, "bytes": length, "pages": pages, "rows": count}


def run(root, n, engine, *, paged=False):
    path = root / "case.csv"
    sample_file(path, n)
    start = perf_counter()
    with path.open("rb") as stream:
        result = import_file(engine, root, stream, "bench", "UTC", "audit", large=True)
    imported = perf_counter()
    assert result["added"] == n
    with transaction(engine, True) as db:
        result = analyze(db, "bench")
        assert result["added"] == 1
    analyzed = perf_counter()
    with transaction(engine, True) as db:
        case = create(
            Create(
                title="Bench",
                reason="Scale",
                author="Test",
                owner="Test",
                alert_ids=[1],
            ),
            db,
        )
        assert case["event_total"] == n
    created = perf_counter()
    pages = {}
    for page in (1, (n - 1) // 100 + 1, (n - 1) // 50 + 1):
        before = perf_counter()
        with transaction(engine) as db:
            case = detail(1, db, page)
        pages[page] = (perf_counter() - before) * 1000
        first = (page - 1) * 50
        assert [e["source_event_id"] for e in case["events"]] == [
            f"E{i:07}" for i in range(first, min(first + 50, n))
        ]
    with transaction(engine) as db:
        if paged:
            exports = {"bundle": measure_bundle(db, n)}
        else:
            exports = {
                "markdown": measure_export(db, n, False),
                "html": measure_export(db, n, True),
            }
    return {
        "size": n,
        "import_s": imported - start,
        "analysis_s": analyzed - imported,
        "create_s": created - analyzed,
        "page_ms": pages,
        **exports,
        "peak_mib": peak_memory(),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--size", type=int, default=1_000_000)
    parser.add_argument(
        "--paged",
        action="store_true",
        help="Measure and verify the offline ZIP instead of single-file exports",
    )
    args = parser.parse_args()
    if not 3 <= args.size <= LARGE_RECORDS:
        parser.error(f"size must be between 3 and {LARGE_RECORDS}")
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        engine = database(root)
        try:
            print(json.dumps(run(root, args.size, engine, paged=args.paged)))
        finally:
            engine.dispose()
