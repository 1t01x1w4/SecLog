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
        write(conn, base)
        written.set()
        assert release.wait(15)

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

    def check(engine):
        with engine.connect() as conn:
            assert conn.info["checkpointing"].is_set()
            seen.append(conn.exec_driver_sql("PRAGMA wal_autocheckpoint").scalar())
        if fail:
            raise RuntimeError("interrupted checkpoint")
        original_checkpoint(engine)

    monkeypatch.setattr(generations, "CHECKPOINT_THRESHOLD", 1)
    monkeypatch.setattr(generations, "checkpoint", check)
    job = wait(client, submit(client))
    # Only the detached publisher keeps the automatic fallback.
    assert seen and set(seen) == {0}
    assert job["state"] == ("failed" if fail else "done")
    assert (events(client) == before) == fail
    with engine.connect() as conn:
        assert not conn.info["checkpointing"].is_set()
        assert conn.exec_driver_sql("PRAGMA wal_autocheckpoint").scalar() == original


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
