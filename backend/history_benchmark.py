"""Measure substring searches over a single very long, disposable case."""

import argparse
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from app.cases import history_counts
from app.db import database, transaction
from app.history import Search, search_entries
from benchmark import peak_memory


def populate(engine, size, varied):
    with transaction(engine, True) as db:
        db.run("""INSERT INTO cases(title,owner,source,created_at)
               VALUES('History','Test','bench','2026-01-01')""")
    for start in range(0, size, 5000):
        with transaction(engine, True) as db:
            db.run(
                """WITH RECURSIVE seq(n) AS (
                    SELECT ? UNION ALL SELECT n+1 FROM seq WHERE n<?)
                INSERT INTO case_entries(case_id,kind,author,recorded_at,content,task)
                SELECT 1,CASE WHEN n%100=0 THEN '任务' ELSE '笔记' END,
                'Test','2026-01-01T00:00:00+00:00',
                printf('调查记录 #%08d 核对证据',n)||
                    CASE WHEN ? THEN char(19968+n%256,20224+n/256%256,20480+n/65536%256) ELSE '' END||
                    CASE WHEN n=? THEN ' 终端隔离复查' ELSE '' END,
                CASE WHEN n%100=0 THEN json_object('target',printf('Task-%08d',n)) END
                FROM seq""",
                (start + 1, min(size, start + 5000), varied, size // 2),
            )


def timed_query(engine, repeats, query, expected, target=None):
    samples = []
    for _ in range(repeats):
        start = perf_counter()
        with transaction(engine) as db:
            result = search_entries(db, 1, query)
        samples.append((perf_counter() - start) * 1000)
        assert result["total"] == expected
        if target:
            assert target in [r["id"] for r in result["items"]]
    return round(median(samples), 2)


def measure(engine, size, repeats, varied=False):
    start = perf_counter()
    populate(engine, size, varied)
    seconds = perf_counter() - start
    with transaction(engine) as db:
        assert history_counts(db, 1)["entry_count"] == size
        indexed = bool(
            db.run("SELECT 1 FROM sqlite_schema WHERE name='entry_fts'").first()
        )
        pages = db.run("PRAGMA page_count").scalar()
        page_size = db.run("PRAGMA page_size").scalar()
    last_task = size // 100 * 100
    queries = {
        "single": (Search(q="隔"), 1, size // 2),
        "pair": (Search(q="隔离"), 1, size // 2),
        "absent_pair": (Search(q="处置"), 0),
        "dense_pair": (Search(q="调查"), size, size),
        "chinese": (Search(q="隔离复查"), 1, size // 2),
        "task": (
            Search(q=f"TASK-{last_task:08d}", kind="任务", author="Test"),
            1,
            last_task,
        ),
        "absent": (Search(q="未匹配的终端"), 0),
        "common": (Search(q="调查记录"), size, size),
        "locate": (Search(locate=size // 2), size, size // 2),
    }
    times = {key: timed_query(engine, repeats, *args) for key, args in queries.items()}
    return {
        "size": size,
        "indexed": indexed,
        "varied": varied,
        "insert_s": round(seconds, 3),
        "database_mib": round(pages * page_size / 2**20, 2),
        "repeats": repeats,
        "median_ms": times,
        "peak_mib": round(peak_memory(), 2),
        "verified": True,
    }


def run(size, repeats, varied=False):
    with TemporaryDirectory() as tmp:
        engine = database(Path(tmp))
        try:
            return measure(engine, size, repeats, varied)
        finally:
            engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size", type=int, default=1_000_000)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument(
        "--varied",
        action="store_true",
        help="Append three varying Han characters per note to exercise cache misses",
    )
    args = parser.parse_args()
    if args.size < 100 or args.repeats < 1:
        parser.error("At least 100 rows and one repetition required")
    print(json.dumps(run(**vars(args))))
