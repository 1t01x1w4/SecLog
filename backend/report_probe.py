"""Exercise the streamed ZIP under a slow consumer and concurrent publication."""

from contextlib import contextmanager, nullcontext
from tempfile import TemporaryFile
from time import perf_counter
from zipfile import ZipFile

from app import reports
from app.case_access import get_case
from app.db import transaction


def snapshot(db):
    return db.run("""SELECT generation, (SELECT count(*) FROM case_entries WHERE case_id=1)
                   FROM analysis_state WHERE source='scale'""").one()


def slow_report(engine, hold, ready, stop, pinned):
    # The control also runs unchanged against 012, which has no spool.
    buffer = nullcontext() if pinned else contextmanager(reports.report_file)()
    with buffer as spool, TemporaryFile() as output:
        with transaction(engine) as db:
            db.actor, db.role = "bench", "admin"
            case = get_case(db, 1)
            before = snapshot(db)
            blocks = reports.chunks(db, case, paged=True)
            if pinned:
                # Control: keep a live read transaction even while the client stalls.
                receive(output, blocks, ready, stop, hold)
            else:
                stream = reports.prepare_download(spool, blocks)
            assert snapshot(db) == before
        if not pinned:
            receive(output, stream, ready, stop, hold)
        with transaction(engine) as fresh:
            after = snapshot(fresh)
        with ZipFile(output) as archive:
            assert "index.html" in archive.namelist()
            entries = sum(
                archive.read(name).count(b'class="entry"')
                for name in archive.namelist()
            )
            assert entries == before[1]
        return after[0] - before[0], after[1] - before[1], entries


def receive(output, stream, ready, stop, hold):
    output.write(next(stream))
    ready.set()
    stop.wait(hold)
    for block in stream:
        output.write(block)


def report_loop(engine, hold, ready, stop, pinned):
    reports = generations = edits = rows = 0
    longest = 0.0
    try:
        while not stop.is_set():
            start = perf_counter()
            flips, changes, count = slow_report(engine, hold, ready, stop, pinned)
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
        "longest_s": round(longest, 2),
    }
