"""Exercise the interval between chunk commits and the atomic visibility flip."""

from threading import Event

import pytest
from test_gateway import APP, NGINX, create, events, run, upload

from app import generations, staging
from app.db import transaction
from app.jobs import start_worker

SOURCE = {"source": "demo"}


def submit(c):
    return c.post("/api/jobs", json=SOURCE).raise_for_status().json()["id"]


def wait(c, num):
    c.app.state.worker.submit(lambda: None).result(timeout=10)
    return c.get(f"/api/jobs/{num}").json()


def prepare(c):
    upload(c, APP, kind="audit")
    run(c)
    create(c)
    upload(c, NGINX)


@pytest.mark.parametrize("conflict", [True, False])
def test_visibility_during_publication(client, monkeypatch, conflict):
    c = client
    prepare(c)
    before = events(c)
    history = c.get("/api/alerts?history=true").json()
    old = c.get("/api/overview").json()
    written, release = Event(), Event()
    write = staging.write_chunks

    def pause(conn, base):
        batches = write(conn, base)
        written.set()
        assert release.wait(15)
        return batches

    monkeypatch.setattr(generations, "BATCH", 2)
    monkeypatch.setattr(staging, "write_chunks", pause)
    num = submit(c)
    try:
        assert written.wait(10)
        with transaction(c.app.state.engine) as db:
            assert db.run("SELECT count(*) FROM previous_empty").scalar() > 0
            assert not db.rows("SELECT * FROM previous_events")
            assert db.run("SELECT count(*) FROM previous_alerts").scalar() > 0
            new = db.run("SELECT max(id) FROM alerts").scalar()
        assert events(c) == before
        assert c.get("/api/alerts?history=true").json() == history
        assert c.get(f"/api/alerts/{new}").status_code == 404
        assert c.get("/api/overview").json() == old
        assert c.get("/api/cases/1").json()["alerts"][0]["current"] == 1
        assert c.post("/api/analyses", json=SOURCE).status_code == 409
        c.post(
            "/api/cases/1/entries",
            json={"author": "test", "kind": "笔记", "content": "保留"},
        ).raise_for_status()
        if conflict:
            upload(c, NGINX)
    finally:
        release.set()
    job = wait(c, num)
    assert c.get("/api/cases/1").json()["entries"][-1]["content"] == "保留"
    if conflict:
        assert job["state"] == "failed"
        assert events(c) == before
        assert c.get("/api/alerts?history=true").json() == history
    else:
        assert job["state"] == "done" and job["result"]["generation"] == num
        assert events(c) != before
        assert c.get(f"/api/alerts/{new}").is_success
        assert c.get("/api/cases/1").json()["alerts"][0]["current"] == 0
        assert wait(c, submit(c))["result"]["generation"] == num


def test_sparse_or_existing_links_keep_individual_undo_rows(client):
    upload(client, APP, kind="audit")
    engine = client.app.state.engine
    with transaction(engine, True) as db:
        db.run("UPDATE events SET peers='prior' WHERE id IN (1,4)")
        db.run(
            "INSERT INTO jobs(source,full,actor,state,created) VALUES('demo',0,'test','running','now')"
        )
        generations.reserve(db, {"id": 1, **SOURCE})
        db.run(
            "CREATE TEMP TABLE projections(id INTEGER PRIMARY KEY,correlation,peers,had_values)"
        )
        db.run("""INSERT INTO projections SELECT id,NULL,'new',peers IS NOT NULL FROM events
                  WHERE id IN (1,2,3,5,6,7)""")
        for start, compact in ((0, False), (2, False), (5, True)):
            bounds = generations.chunk_bounds(db, "projections", start, 2)
            assert bounds[-1] == compact
            generations.write_events(db, *bounds)
        assert db.run("SELECT count(*) FROM previous_events").scalar() == 4
        assert db.run("SELECT count(*) FROM previous_empty").scalar() == 1
        db.run("DROP TABLE projections")
    query = "SELECT id,peers,correlation FROM events WHERE id<=7 ORDER BY id"
    with transaction(engine) as db:
        rows = db.rows(query)
        generations.restore_page(db, rows)
        assert [r["peers"] for r in rows] == [
            "prior",
            None,
            None,
            "prior",
            None,
            None,
            None,
        ]
    with engine.connect() as conn:
        generations.recover(conn)
    with transaction(engine) as db:
        assert db.rows(query) == rows


@pytest.mark.parametrize("fail", [False, True])
def test_checkpoint_during_publication(client, monkeypatch, fail):
    prepare(client)
    engine = client.app.state.engine
    with engine.connect() as conn:
        original = conn.exec_driver_sql("PRAGMA wal_autocheckpoint").scalar()
    before = events(client)
    seen = []
    original_checkpoint = generations.checkpoint

    def check(worker):
        with worker.begin():
            assert worker.exec_driver_sql("PRAGMA main.cache_size").scalar() == -24576
            assert worker.exec_driver_sql("PRAGMA temp.cache_size").scalar() == -8192
            assert worker.exec_driver_sql("PRAGMA temp_store").scalar() == 1
        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA main.cache_size").scalar() == -8192
            assert conn.info["checkpointing"].is_set()
            seen.append(conn.exec_driver_sql("PRAGMA wal_autocheckpoint").scalar())
        if fail:
            raise RuntimeError("interrupted checkpoint")
        return original_checkpoint(worker)

    monkeypatch.setattr(generations, "checkpoint", check)
    job = wait(client, submit(client))
    # Foreground requests must not run checkpoints on commit.
    assert seen and set(seen) == {0}
    assert job["state"] == ("failed" if fail else "done")
    assert (events(client) == before) == fail
    with engine.connect() as conn:
        assert not conn.info["checkpointing"].is_set()
        assert conn.exec_driver_sql("PRAGMA wal_autocheckpoint").scalar() == original


def test_checkpoint_never_holds_the_writer_turn(client, monkeypatch):
    prepare(client)
    started = Event()
    resume = Event()
    original = generations.checkpoint

    def pause(worker):
        started.set()
        assert resume.wait(timeout=8)
        return original(worker)

    monkeypatch.setattr(generations, "checkpoint", pause)
    job = submit(client)
    try:
        assert started.wait(timeout=5)
        with client.app.state.engine.connect() as conn:
            assert conn.info["admission"].idle.is_set()
            assert not conn.info["admission"].active_requests
        client.post(
            "/api/cases/1/entries",
            json={
                "author": "test",
                "kind": "笔记",
                "content": "checkpoint",
            },
        ).raise_for_status()
        assert client.get("/api/cases/1").json()["alerts"][0]["current"] == 1
    finally:
        resume.set()
    assert wait(client, job)["state"] == "done"
    assert client.get("/api/cases/1").json()["entries"][-1]["content"] == "checkpoint"


def test_alert_index_is_read_before_taking_writer_turn(client, monkeypatch):
    prepare(client)
    original = generations.warm_alert_index
    seen = []

    def observe(db, lo, hi):
        assert db._gate.idle.is_set()
        assert 0 < hi - lo <= 1
        seen.append((lo, hi))
        original(db, lo, hi)

    monkeypatch.setattr(generations, "LARGE_ALERT_HISTORY", 1)
    monkeypatch.setattr(generations, "INDEXED_ALERT_BATCH", 1)
    monkeypatch.setattr(generations, "warm_alert_index", observe)
    job = wait(client, submit(client))
    assert job["state"] == "done" and seen
    assert job["result"]["max_batch_ms"]["new_alerts"] >= 0
    assert len(seen) == job["result"]["added"]
    assert generations.next_limit(1, 1, 0.050) == 1


def test_large_checkpoint_reports_pinned_frames(client):
    engine = client.app.state.engine
    with engine.connect() as worker, transaction(engine) as snapshot:
        snapshot.run("SELECT count(*) FROM jobs").scalar()
        with worker.begin():
            worker.exec_driver_sql("PRAGMA wal_autocheckpoint=0")
            worker.exec_driver_sql("CREATE TABLE large_test(payload BLOB)")
            worker.exec_driver_sql("INSERT INTO large_test VALUES(zeroblob(18000000))")
        assert generations.checkpoint(worker) > 0
        assert snapshot.run("SELECT count(*) FROM jobs").scalar() == 0
    with engine.connect() as conn:
        assert generations.checkpoint(conn) == 0


@pytest.mark.parametrize(
    ("backlog", "pressure", "expected"),
    [
        (generations.PINNED_FRAMES, True, True),
        (generations.PINNED_FRAMES - 1, True, False),
        (generations.PINNED_FRAMES, False, False),
    ],
)
def test_pacing_requires_both_backlog_and_foreground_pressure(
    client, monkeypatch, backlog, pressure, expected
):
    prepare(client)
    pauses = []
    monkeypatch.setattr(generations, "sleep", pauses.append)
    monkeypatch.setattr(generations, "checkpoint", lambda conn: backlog)
    with client.app.state.engine.connect() as conn:
        gate = conn.info["admission"]
    monkeypatch.setattr(gate, "under_pressure", lambda: pressure)
    monkeypatch.setattr(gate, "publisher_delay", lambda: 0)
    assert wait(client, submit(client))["state"] == "done"
    assert bool(pauses) is expected
    assert all(t == 2 * generations.FOREGROUND_GRACE for t in pauses)


def test_checkpoint_budget_counts_only_indexed_rows(client, monkeypatch):
    checkpoints = []
    batches = [0, 256, 256, 0, 0, 0, 0, 512, 128]
    progress = []

    def record(worker):
        assert worker.info["admission"].idle.is_set()
        checkpoints.append(len(progress))
        return 0

    def write(worker, base, after_commit):
        for rows in batches:
            progress.append(rows)
            after_commit(rows)
        return {}

    monkeypatch.setattr(generations, "checkpoint", record)
    monkeypatch.setattr(generations, "write_batches", write)
    with client.app.state.engine.connect() as worker:
        generations.write_chunks(worker, 0)
    assert checkpoints == [0, 3, 7, 8, 9]


def test_commit_cost_limits_batch_growth():
    assert generations.next_limit(256, 768, 0.050, floor=128) == 128
    assert generations.next_limit(128, 768, 0.050, floor=128) == 128
    assert generations.next_limit(256, 768, 0.005, floor=128) == 384
    assert generations.next_limit(3000, 9000, 0.050) == 1500
    assert generations.next_limit(1000, 9000, 0.050) == 1000
    assert generations.next_limit(3000, 9000, 0.020) == 3000
    assert generations.next_limit(8000, 9000, 0.003) == 9000


@pytest.mark.parametrize("published", [False, True])
def test_restart_recovery(client, monkeypatch, published):
    c = client
    prepare(c)
    before = events(c)
    with monkeypatch.context() as patch:
        # Leave the durable journal behind exactly as an interrupted process would.
        patch.setattr(staging, "recover", lambda conn: None)
        if not published:

            def stop(*args):
                raise RuntimeError("stop before commit")

            patch.setattr(staging, "publish", stop)
        job = wait(c, submit(c))
    assert job["state"] == ("done" if published else "failed")
    engine = c.app.state.engine
    with transaction(engine) as db:
        assert db.one("SELECT published FROM publication")["published"] == published
    for _ in range(2):
        start_worker(engine).shutdown()
    assert (events(c) != before) == published
    with transaction(engine) as db:
        assert not db.rows("PRAGMA foreign_key_check")
        for table in (
            "publication",
            "previous_empty",
            "previous_events",
            "previous_alerts",
        ):
            assert not db.rows(f"SELECT * FROM {table}")
        if not published:
            assert db.run("SELECT count(*) FROM alerts WHERE current=0").scalar() == 0
