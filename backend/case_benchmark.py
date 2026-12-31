"""Exercise deep seeks and both export streams on one long, equal-time R02 alert."""

import argparse
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from time import perf_counter
from zipfile import ZipFile

from app.batches import analyze, import_file
from app.book import DIRECTORY_SIZE, PAGE_SIZE
from app.case_access import get_case
from app.cases import (
    HISTORY_SIZE,
    Create,
    case_info,
    cited_timeline,
    create,
    detail,
    history,
)
from app.db import database, transaction
from app.evidence import rebuild_timeline
from app.history import Search
from app.ingest import HEADER
from app.reports import EARLY_ROWS, chunks, render
from app.spool import MIB, OutputSpool, ReportSpace
from app.streaming import LARGE_RECORDS
from app.transfer import Transfer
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


def seed_history(db, n):
    """Simulate many historical one-event alert snapshots and notes on an existing case."""
    db.run(
        """INSERT INTO alerts(source,rule,version,group_key,start_at,end_at,trigger_id,
        triggered_at,severity,fingerprint,snapshot,current)
        SELECT source,'R02','1.0','bench-user',occurred_at_utc,occurred_at_utc,source_event_id,
        occurred_at_utc,'高','bench-'||id,'history-'||id,0 FROM events WHERE id<=? ORDER BY id""",
        (n,),
    )
    db.run("INSERT INTO case_alerts SELECT 1,id FROM alerts WHERE id>1")
    db.run(
        "INSERT INTO alert_events(alert_id,event_id,role) SELECT id,id-1,'触发' FROM alerts WHERE id>1"
    )
    db.run(
        """INSERT INTO case_entries(case_id,kind,author,recorded_at,content,event_id)
        SELECT 1,'笔记','Test',occurred_at_utc,'Note-'||id,id FROM events WHERE id<=? ORDER BY id""",
        (n,),
    )
    rebuild_timeline(db, 1)


def verify_chapter(archive, key, count, pattern, start):
    pages = (count + PAGE_SIZE - 1) // PAGE_SIZE
    groups = (pages + DIRECTORY_SIZE - 1) // DIRECTORY_SIZE
    index = archive.read("index.html")
    actual = 0
    for group in range(1, groups + 1):
        contents = index
        if groups > 1:
            name = f"{key}-index-{group}.html"
            assert name.encode() in index
            contents = archive.read(name)
        for num in range(
            (group - 1) * DIRECTORY_SIZE + 1, min(group * DIRECTORY_SIZE, pages) + 1
        ):
            name = f"{key}-{num}.html"
            assert name.encode() in contents
            ids = re.findall(pattern, archive.read(name))
            assert len(ids) == min(PAGE_SIZE, count - actual)
            for row in ids:
                assert int(row) == start + actual
                actual += 1
    assert actual == count
    return pages, groups if groups > 1 else 0


def parallel_bundles(engine, n, history, downloads):
    space = ReportSpace.from_env()
    start = perf_counter()
    # Each request has its own connection and private output. Reader 0
    # consumes immediately, the others pause until the render is complete.
    with (
        ThreadPoolExecutor(downloads) as readers,
        ThreadPoolExecutor(downloads) as producers,
    ):
        futures = [
            readers.submit(measure_bundle, engine, n, history, space, producers, i > 0)
            for i in range(downloads)
        ]
        results = [f.result() for f in futures]
    assert space.used == 0 and space.output == 0
    assert space.peak <= space.limit and engine.pool.checkedout() == 0
    return {
        "bundle": results[0],
        "paused_downloads": results[1:],
        "export_space": {
            "limit_mib": space.limit / MIB,
            "peak_reserved_mib": space.peak / MIB,
            "peak_output_reserved_mib": space.peak_output / MIB,
            "remaining_reserved_mib": space.used / MIB,
            "elapsed_with_validation_s": round(perf_counter() - start, 3),
        },
    }


def measure_bundle(engine, n, history, space, pool, pause):
    start = perf_counter()
    with (
        closing(OutputSpool(space)) as spool,
        closing(Transfer(spool)) as transfer,
        TemporaryFile() as file,
    ):

        def produce():
            with transaction(engine) as db:
                return render(transfer, db, get_case(db, 1), paged=True)

        stream = transfer.start(pool, produce)
        first = next(stream)
        first_ms = (perf_counter() - start) * 1000
        assert first.startswith(b"PK")
        early = max(n, history + 1) >= EARLY_ROWS
        if early:
            assert f"{n} 条主事件".encode() in first
        file.write(first)
        if pause:
            transfer.job.result()
        for block in stream:
            file.write(block)
        elapsed = perf_counter() - start
        length = file.tell()
        with ZipFile(file) as archive:
            pages, directories = verify_chapter(
                archive, "events", n, rb">E([0-9]{7})<br>", 0
            )
            files = pages + 1 + int(early)
            if early:
                assert archive.namelist()[0] == "overview.txt"
                overview = archive.read("overview.txt").decode()
                assert (
                    f"{history + 1} 条调查记录" in overview and "index.html" in overview
                )
            if history:
                for key, pattern in (
                    ("alerts", rb"<strong>#([0-9]+) "),
                    ("entries", rb"<small>#([0-9]+) "),
                ):
                    parts, groups = verify_chapter(
                        archive, key, history + 1, pattern, 1
                    )
                    files += parts
                    directories += groups
            assert len(archive.namelist()) == files + directories
            assert archive.testzip() is None
    return {
        "seconds": elapsed,
        "first_block_ms": round(first_ms, 2),
        "first_block_bytes": len(first),
        "bytes": length,
        "pages": pages,
        "rows": n,
        "directories": directories,
        "files": files + directories,
    }


def measure_history(engine, total):
    start = perf_counter()
    with transaction(engine) as db:
        case = detail(1, db)
    times = {"first_ms": round((perf_counter() - start) * 1000, 2)}
    assert case["entry_count"] == case["alert_count"] == total
    assert len(case["entries"]) == len(case["alerts"]) == HISTORY_SIZE
    for section in ("entries", "alerts"):
        times[section] = {}
        for name, before in (("middle", total // 2), ("oldest", HISTORY_SIZE + 1)):
            start = perf_counter()
            with transaction(engine) as db:
                page = history(1, section, db, Search(before=before))
            times[section][name + "_ms"] = round((perf_counter() - start) * 1000, 2)
            assert [row["id"] for row in page["items"]] == list(
                range(before - HISTORY_SIZE, before)
            )
            assert page["next_before"] == (
                before - HISTORY_SIZE if name == "middle" else None
            )
    for name, query in (
        (
            "search",
            Search(kind="笔记", q=f"Note-{total - 1}", author="Test", cited=True),
        ),
        ("locate", Search(locate=total // 2)),
    ):
        start = perf_counter()
        with transaction(engine) as db:
            page = history(1, "entries", db, query)
        times[name + "_ms"] = round((perf_counter() - start) * 1000, 2)
        if name == "search":
            assert page["total"] == 1 and page["items"][0]["id"] == total
        else:
            assert any(item["id"] == total // 2 for item in page["items"])
    start = perf_counter()
    with transaction(engine) as db:
        target = cited_timeline(1, total, db)
    times["cited_timeline_ms"] = round((perf_counter() - start) * 1000, 2)
    assert target["focus_id"] == total - 1
    assert target["focus_id"] in [row["id"] for row in target["events"]]
    return times


def run(root, n, engine, *, paged=False, history=0, downloads=1):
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
    workbench = None
    if history:
        with transaction(engine, True) as db:
            seed_history(db, history)
        workbench = measure_history(engine, history + 1)
    if paged:
        exports = parallel_bundles(engine, n, history, downloads)
    else:
        with transaction(engine) as db:
            exports = {
                "markdown": measure_export(db, n, False),
                "html": measure_export(db, n, True),
            }
    return {
        "size": n,
        "extra_history": history,
        "workbench": workbench,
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
    parser.add_argument(
        "--history",
        type=int,
        default=0,
        help="Add synthetic historical snapshots and notes to a paged export",
    )
    parser.add_argument(
        "--downloads",
        type=int,
        choices=range(1, 4),
        default=1,
        help="Parallel ZIP downloads, all but the first pause after the first block",
    )
    args = parser.parse_args()
    if args.downloads != 1 and not args.paged:
        parser.error("--downloads requires --paged")
    if args.history and (not args.paged or not PAGE_SIZE <= args.history <= args.size):
        parser.error(
            f"--history requires --paged and {PAGE_SIZE} to size additional records"
        )
    if not 3 <= args.size <= LARGE_RECORDS:
        parser.error(f"size must be between 3 and {LARGE_RECORDS}")
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        engine = database(root)
        try:
            print(
                json.dumps(
                    run(
                        root,
                        args.size,
                        engine,
                        paged=args.paged,
                        history=args.history,
                        downloads=args.downloads,
                    )
                )
            )
        finally:
            engine.dispose()
