from io import BytesIO

from app.batches import analyze, import_file
from app.db import database, transaction
from app.ingest import HEADER
from app.main import ROOT


def test_batch_boundaries_and_reanalysis(tmp_path):
    engine = database(tmp_path)
    try:
        rows = [
            f"{i},2026-11-12 09:00:00,U-A,VERIFY,FAIL,V-{i},192.0.2.10,,"
            for i in range(1005)
        ]
        lines = [
            ",".join(HEADER),
            *rows,
            rows[0],
            rows[500].replace("V-500", "V-other"),
            "bad",
        ]
        data = BytesIO("\n".join(lines).encode())
        stats = import_file(engine, tmp_path, data, "batch", "UTC")
        assert [stats[k] for k in ("added", "duplicates", "conflicts", "rejected")] == [
            1005,
            1,
            1,
            1,
        ]
        with transaction(engine, True) as db:
            assert analyze(db, "batch")["added"] == 1005
            assert (
                db.run("""SELECT count(*) FROM alerts a JOIN alert_events ae ON a.id=ae.alert_id
              JOIN events e ON e.id=ae.event_id WHERE a.trigger_id=e.source_event_id AND a.current=1""").scalar()
                == 1005
            )
            assert (
                db.run("SELECT count(*) FROM import_rows WHERE event_id=1").scalar()
                == 2
            )
            before = db.run("SELECT total_changes()").scalar()
            result = analyze(db, "batch")
            assert result["added"] == result["superseded"] == 0
            assert db.run("SELECT total_changes()").scalar() == before
    finally:
        engine.dispose()


def test_equal_time_candidates_and_no_rewrites(tmp_path):
    engine = database(tmp_path)
    try:
        for kind, name in (
            ("audit", "gateway-audit.csv"),
            ("linux", "linked-ssh.txt"),
            ("nginx", "nginx-demo.jsonl"),
        ):
            raw = (ROOT / "examples" / name).read_bytes()
            if kind == "audit":
                raw = raw.replace(b"09:00:10", b"09:00:00")
            import_file(engine, tmp_path, BytesIO(raw), "batch", "Asia/Shanghai", kind)
        with transaction(engine, True) as db:
            analyze(db, "batch")
            first, second = db.rows(
                "SELECT peers,correlation FROM events WHERE source_event_id IN ('501','502')"
            )
            assert first["peers"] and first["peers"] == second["peers"]
            assert first["correlation"] != second["correlation"]
            before = db.run("SELECT total_changes()").scalar()
            assert analyze(db, "batch")["added"] == 0
            assert db.run("SELECT total_changes()").scalar() == before
    finally:
        engine.dispose()
