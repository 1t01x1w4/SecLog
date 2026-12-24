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
            assert db.run("SELECT count(*) FROM previous_events").scalar() > 0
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
        for table in ("publication", "previous_events", "previous_alerts"):
            assert not db.rows(f"SELECT * FROM {table}")
        if not published:
            assert db.run("SELECT count(*) FROM alerts WHERE current=0").scalar() == 0
