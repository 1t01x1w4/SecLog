"""Web isolation, archive integrity and background publication invariants."""

import secrets
import sqlite3
import threading
from contextlib import closing

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError as ConstraintError

from app import jobs, staging
from app.access import audit
from app.db import database, transaction
from app.ledger import IntegrityError
from app.main import ROOT

SOURCE = {"source": "test"}


def sample(c):
    data = (ROOT / "examples/vsec-demo.csv").read_bytes()
    c.post(
        "/api/imports",
        data={**SOURCE, "timezone": "UTC"},
        files={"file": ("sample", data)},
    ).raise_for_status()


def setup_case(c):
    sample(c)
    c.post("/api/analyses", json=SOURCE).raise_for_status()
    body = {
        "title": "private",
        "alert_ids": [1],
        "owner": "other",
        "author": "other",
        "reason": "internal",
    }
    c.post("/api/cases", json=body).raise_for_status()


def test_scope_permissions_and_revocation(client):
    c = client
    setup_case(c)
    login = {"name": "other", "password": secrets.token_urlsafe()}
    c.post("/api/users", json={**login, "role": "analyst"}).raise_for_status()
    admin = c.cookies["seclog_session"]
    c.cookies.clear()
    c.post("/api/login", json=login).raise_for_status()
    member = c.cookies["seclog_session"]

    def switch(token):
        c.cookies.clear()
        c.cookies.set("seclog_session", token)

    def grant(permission):
        switch(admin)
        c.post(
            "/api/cases/1/members", json={"username": "other", "permission": permission}
        ).raise_for_status()
        switch(member)

    assert c.get("/api/cases").json() == []
    for path in (
        "cases/1",
        "cases/1/timeline",
        "cases/1/history/entries",
        "cases/1/history/entries?locate=1",
        "cases/1/entries/1/timeline",
        "cases/1/history/alerts",
        "cases/1/report.md",
        "cases/1/report.md?preview=true",
        "cases/1/report.html",
        "cases/1/report.zip",
        "alerts/1",
    ):
        assert c.get("/api/" + path).status_code == 404
    assert c.get("/api/alerts?history=true").json()["total"] == 2
    summary = c.get("/api/overview?source=test").json()
    assert summary["cases"] == [] and len(summary["latest"]) == 2
    assert c.get("/api/cases/1/members").status_code == 403
    assert c.get("/api/audit/integrity").status_code == 403
    assert c.get("/api/audit/replica").status_code == 403
    assert c.post("/api/audit/replica").status_code == 403
    assert (
        c.post(
            "/api/cases/1/members", json={"username": "other", "permission": "edit"}
        ).status_code
        == 403
    )
    note = {"kind": "笔记", "content": "checked", "author": "fake"}
    assert c.post("/api/cases/1/entries", json=note).status_code == 404
    grant("read")
    assert not c.get("/api/cases").json()[0]["can_edit"]
    assert c.get("/api/cases/1/report.html").is_success
    assert c.get("/api/alerts/1").is_success
    for path, body in (
        ("entries", note),
        ("transitions", {"reason": "x", "author": "x", "status": "待复核"}),
        ("alerts", {"reason": "x", "author": "x", "alert_ids": [2]}),
    ):
        assert c.post("/api/cases/1/" + path, json=body).status_code == 403
    grant("edit")
    case = c.post("/api/cases/1/entries", json=note).json()
    assert case["entries"][-1]["author"] == "other"
    history_url = "/api/cases/1/history/entries?size=1&before=2"
    assert c.get(history_url).json()["items"][0]["kind"] == "关联"
    grant("remove")
    assert c.get(history_url).status_code == 404
    assert c.get("/api/cases/1").status_code == 404
    assert c.get("/api/alerts/1").status_code == 404
    switch(admin)
    assert c.get("/api/audit/integrity").json()["valid"]
    assert "change_member" in c.get("/api/audit").text


def test_viewer_role_limits_grants(client):
    c = client
    setup_case(c)
    c.post(
        "/api/users",
        json={"name": "reader", "password": secrets.token_urlsafe(), "role": "viewer"},
    ).raise_for_status()
    path = "/api/cases/1/members"
    assert (
        c.post(path, json={"username": "reader", "permission": "edit"}).status_code
        == 422
    )
    assert c.post(path, json={"username": "reader", "permission": "read"}).is_success


def test_archive_key_change_stops_writes(client):
    engine = client.app.state.engine
    with transaction(engine) as db:
        key = db.ledger.secret
    key.write_bytes(secrets.token_bytes(32))
    assert not client.get("/api/audit/integrity").json()["valid"]
    assert (
        client.post(
            "/api/users",
            json={
                "name": "reader",
                "password": secrets.token_urlsafe(),
                "role": "viewer",
            },
        ).status_code
        == 503
    )
    assert "reader" not in client.get("/api/users").text


def test_publish_fails_atomically(client, monkeypatch):
    c = client
    sample(c)
    publish = staging.publish

    def interrupt(*args):
        publish(*args)
        raise RuntimeError("after publish")

    monkeypatch.setattr(staging, "publish", interrupt)
    c.post("/api/jobs", json=SOURCE).raise_for_status()
    c.app.state.worker.submit(lambda: None).result(timeout=8)
    assert c.get("/api/jobs/1").json()["state"] == "failed"
    assert c.get("/api/alerts").json()["total"] == 0
    assert c.get("/api/imports").json()[0]["analyzed"] == 0
    with transaction(c.app.state.engine) as db:
        assert not db.rows("SELECT * FROM analysis_state")


def test_audit_append_only_and_rollback(client):
    c = client
    engine = c.app.state.engine
    before = c.get("/api/audit/integrity").json()
    assert before["valid"] and before["count"] == 2
    for sql in (
        "UPDATE audit_log SET actor='changed'",
        "DELETE FROM audit_log",
        "INSERT OR REPLACE INTO audit_log SELECT * FROM audit_log WHERE id=1",
    ):
        with pytest.raises(ConstraintError), transaction(engine, True) as db:
            db.run(sql)
    with pytest.raises(RuntimeError), transaction(engine, True) as db:
        audit(db, "test", "rollback")
        raise RuntimeError
    assert c.get("/api/audit/integrity").json() == before


@pytest.mark.parametrize("damage", ["edit", "tail", "archive"])
def test_integrity_fails_on_inconsistent_history(client, damage):
    engine = client.app.state.engine
    with transaction(engine, True) as db:
        if damage == "edit":
            db.run("DROP TRIGGER audit_immutable")
            db.run("UPDATE audit_log SET actor='changed' WHERE id=1")
        elif damage == "tail":
            db.run("DROP TRIGGER audit_no_delete")
            db.run("DELETE FROM audit_log WHERE id=2")
        else:
            with closing(db.ledger.open_archive()) as copy, copy:
                copy.execute("UPDATE records SET payload=x'00' WHERE id=2")
    assert not client.get("/api/audit/integrity").json()["valid"]
    with engine.connect() as conn, pytest.raises(IntegrityError):
        conn.info["ledger"].check(conn, recover=True)


def test_legacy_baseline_and_archive_recovery(tmp_path):
    config = Config()
    config.set_main_option("script_location", str(ROOT / "backend/migrations"))
    engine = create_engine("sqlite:///" + (tmp_path / "seclog.db").as_posix())
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "007")
        conn.exec_driver_sql(
            "INSERT INTO audit_log VALUES(1,'then','old','登录','',200)"
        )
        conn.exec_driver_sql(
            "INSERT INTO cases(title,owner,source,created_at) VALUES('old','old','demo','then')"
        )
    engine.dispose()
    engine = database(tmp_path)
    with transaction(engine, True) as db:
        assert not db.rows("SELECT * FROM case_members")
        assert len(db.one("SELECT tag FROM audit_log")["tag"]) == 64
        audit(db, "staff", "test")
    engine.dispose()
    with (
        closing(sqlite3.connect(tmp_path / "audit-ledger/archive.db")) as archive,
        archive,
    ):
        archive.execute("DELETE FROM records WHERE id=2")
    engine = database(tmp_path)
    with engine.connect() as conn:
        assert conn.info["ledger"].check(conn)["count"] == 2
    engine.dispose()


@pytest.mark.parametrize("conflict", ["none", "rules", "import", "role"])
def test_concurrent_case_write_and_job_publish(client, monkeypatch, conflict):
    c = client
    setup_case(c)
    sample(c)
    staged, release = threading.Event(), threading.Event()
    analyze = jobs.analyze

    def pause(*args, **kwargs):
        result = analyze(*args, **kwargs)
        staged.set()
        assert release.wait(8)
        return result

    monkeypatch.setattr(jobs, "analyze", pause)
    c.post("/api/jobs", json={**SOURCE, "full": True}).raise_for_status()
    try:
        assert staged.wait(5)
        assert c.get("/api/jobs/1").json()["state"] == "running"
        c.post(
            "/api/cases/1/entries",
            json={"kind": "笔记", "content": "during analysis", "author": "test"},
        ).raise_for_status()
        if conflict == "rules":
            c.post(
                "/api/rules/R02",
                json={"version": "1.0", "enabled": True, "threshold": 7, "minutes": 10},
            ).raise_for_status()
        elif conflict == "import":
            sample(c)
        elif conflict == "role":
            with transaction(c.app.state.engine, True) as db:
                db.run("UPDATE users SET role='viewer'")
    finally:
        release.set()
    c.app.state.worker.submit(lambda: None).result(timeout=8)
    row = c.get("/api/jobs/1").json()
    assert row["state"] == ("done" if conflict == "none" else "failed")
    assert c.get("/api/imports").json()[0]["analyzed"] == int(conflict == "none")
    with transaction(c.app.state.engine) as db:
        assert (
            db.one("SELECT content FROM case_entries ORDER BY id DESC LIMIT 1")[
                "content"
            ]
            == "during analysis"
        )
