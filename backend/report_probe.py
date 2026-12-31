"""Exercise the streamed ZIP under a slow consumer and concurrent publication."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from tempfile import TemporaryFile
from time import perf_counter
from zipfile import ZipFile

from app import reports
from app.case_access import get_case
from app.db import transaction
from app.transfer import Transfer


def snapshot(db):
    return db.run("""SELECT generation, (SELECT count(*) FROM case_entries WHERE case_id=1)
                   FROM analysis_state WHERE source='scale'""").one()


def slow_report(engine, hold, ready, stop, pinned):
    start = perf_counter()
    with (
        ThreadPoolExecutor(max_workers=1) as pool,
        contextmanager(reports.report_file)() as spool,
        closing(Transfer(spool)) as transfer,
        TemporaryFile() as output,
    ):
        before = None

        def produce():
            nonlocal before
            with transaction(engine) as db:
                db.actor, db.role = "bench", "admin"
                case = get_case(db, 1)
                before = snapshot(db)
                if pinned:
                    response = receive(
                        output, reports.chunks(db, case, paged=True), ready, stop, hold
                    )
                else:
                    response = reports.render(transfer, db, case, paged=True)
                assert snapshot(db) == before
                return response

        if pinned:
            first = produce()
        else:
            first = receive(output, transfer.start(pool, produce), ready, stop, hold)
        with transaction(engine) as fresh:
            after = snapshot(fresh)
        with ZipFile(output) as archive:
            assert "index.html" in archive.namelist()
            entries = sum(
                archive.read(name).count(b'class="entry"')
                for name in archive.namelist()
            )
            assert entries == before[1]
        return after[0] - before[0], after[1] - before[1], entries, first - start


def receive(output, stream, ready, stop, hold):
    output.write(next(stream))
    first = perf_counter()
    ready.set()
    stop.wait(hold)
    for block in stream:
        output.write(block)
    return first


def report_loop(engine, hold, ready, stop, pinned):
    reports = generations = edits = rows = 0
    longest = max_first = 0.0
    try:
        while not stop.is_set():
            start = perf_counter()
            flips, changes, count, first = slow_report(
                engine, hold, ready, stop, pinned
            )
            max_first = max(max_first, first)
            longest = max(longest, perf_counter() - start)
            reports += 1
            generations += flips
            edits += changes
            rows += count
            # Leave a window for SQLite to catch up between slow reads.
            stop.wait(min(hold / 4, 2))
    finally:
        stop.set()
        ready.set()
    return {
        "pinned": pinned,
        "reports": reports,
        "overlapping_publications": generations,
        "overlapping_edits": edits,
        "verified_entries": rows,
        "max_first_block_ms": round(max_first * 1000, 2),
        "longest_s": round(longest, 2),
    }
