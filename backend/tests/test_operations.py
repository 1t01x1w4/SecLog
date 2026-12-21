import secrets
import threading
import time

from fastapi.testclient import TestClient

from app import jobs
from app.db import transaction
from app.main import ROOT, create_app

DATA = (ROOT / "examples/vsec-demo.csv").read_bytes()
HEADERS = {"X-SecLog": "1"}
SOURCE = {"source": "demo"}


def upload(c):
    result = c.post(
        "/api/imports",
        data={**SOURCE, "timezone": "Asia/Shanghai"},
        files={"file": ("demo.csv", DATA)},
    )
    assert result.json()["added"] == 18


def wait(c, num):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        row = c.get(f"/api/jobs/{num}").json()
        if row["finished"]:
            return row
        time.sleep(0.04)
    raise AssertionError("job timed out")


def test_bootstrap_auth_and_logout(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url="http://localhost", headers=HEADERS) as c:
        secret = secrets.token_urlsafe()
        login = {"name": "staff", "password": secret}
        assert c.get("/api/session").json() == {"initial": True, "user": None}
        assert c.post("/api/login", json=login).status_code == 401
        for path in (
            "events",
            "imports",
            "overview",
            "users",
            "jobs",
            "audit",
            "rules",
            "cases/1/report.html",
        ):
            assert c.get("/api/" + path).status_code == 401
        response = c.post("/api/login", json={**login, "setup": app.state.setup})
        assert response.json()["role"] == "admin"
        assert "HttpOnly" in response.headers["set-cookie"]
        assert secret not in c.get("/api/users").text
        assert secret not in c.get("/api/audit").text
        assert (
            c.post(
                "/api/users/staff", json={"role": "viewer", "enabled": False}
            ).status_code
            == 409
        )
        assert c.post("/api/logout", json={}).is_success
        assert c.get("/api/events").status_code == 401
        assert (
            c.post(
                "/api/login", json={**login, "name": "other", "setup": app.state.setup}
            ).status_code
            == 401
        )
        assert c.post("/api/login", json=login).is_success
        for _ in range(5):
            assert (
                c.post("/api/login", json={**login, "name": "unknown"}).status_code
                == 401
            )
        assert (
            c.post("/api/login", json={**login, "name": "unknown"}).status_code == 429
        )


def test_password_rotation_revokes_all_sessions(client):
    c = client
    user = {"name": "只读", "password": secrets.token_urlsafe()}
    assert c.post("/api/users", json={**user, "role": "viewer"}).is_success
    assert c.post("/api/login", json=user).is_success
    c.cookies.clear()
    assert c.post("/api/login", json=user).is_success
    body = {"current": user["password"], "replacement": secrets.token_urlsafe()}
    assert (
        c.post(
            "/api/password", json={**body, "current": secrets.token_urlsafe()}
        ).status_code
        == 403
    )
    assert c.post("/api/password", json=body).is_success
    with transaction(c.app.state.engine) as db:
        assert not db.rows(
            "SELECT username FROM sessions WHERE username=?", user["name"]
        )
    assert c.post("/api/password", json=body).status_code == 401
    assert c.post("/api/login", json=user).status_code == 401
    assert c.post(
        "/api/login", json={**user, "password": body["replacement"]}
    ).is_success


def test_permissions_audit_and_session_revocation(client):
    c = client
    login = {"name": "alice", "password": secrets.token_urlsafe()}
    assert c.post("/api/users", json={**login, "role": "analyst"}).is_success
    admin_cookie = c.cookies["seclog_session"]
    c.cookies.clear()
    assert c.post("/api/login", json=login).is_success
    assert c.get("/api/users").status_code == 403
    assert c.get("/api/audit").status_code == 403
    assert c.post("/api/rules/R01", json={}).status_code == 403
    upload(c)
    c.post("/api/analyses", json=SOURCE)
    case = c.post(
        "/api/cases",
        json={
            "title": "test",
            "owner": "ops",
            "reason": "sample",
            "author": "spoofed",
            "alert_ids": [1],
        },
    ).json()
    assert case["entries"][0]["author"] == "alice"
    assert c.get("/api/cases/1/report.html").is_success
    assert c.get("/api/cases/1/report.md?preview=true").is_success
    c.cookies.clear()
    c.cookies.set("seclog_session", admin_cookie)
    assert c.post(
        "/api/users/alice", json={"role": "viewer", "enabled": True}
    ).is_success
    log = c.get("/api/audit?actor=alice").json()["items"]
    assert all(row["actor"] == "alice" for row in log)
    assert {"create", "请求报告", "预览报告", "导入日志", "请求失败"} <= {
        row["action"] for row in log
    }
    assert any(row["status"] == 403 for row in log)
    with transaction(c.app.state.engine) as db:
        assert (
            db.run("SELECT count(*) FROM sessions WHERE username='alice'").scalar() == 0
        )
    c.cookies.clear()
    assert c.post("/api/login", json=login).json()["role"] == "viewer"
    assert c.get("/api/overview").is_success
    for path in ("cases", "jobs", "analyses", "rules/R01", "users"):
        assert c.post("/api/" + path, json={}).status_code == 403
    assert (
        c.post("/api/imports", data=SOURCE, files={"file": ("test", DATA)}).status_code
        == 403
    )


def test_rules_versioning_and_aggregates(client):
    c = client
    upload(c)

    def run():
        return c.post("/api/analyses", json=SOURCE).json()

    assert run()["added"] == 3
    assert run()["mode"] == "unchanged"
    summary = c.get("/api/overview?source=demo").json()
    assert summary["pending"] == 3 and summary["sources"][0]["n"] == 18
    assert sum(r["n"] for r in summary["trend"]) == 3
    assert c.get("/api/overview?source=missing").json()["latest"] == []
    config = {"version": "1.0", "enabled": True, "threshold": 2, "minutes": 7}
    path = "/api/rules/R02"
    assert c.post("/api/rules/R03", json=config).status_code == 422
    assert c.post(path, json={**config, "minutes": 0}).status_code == 422
    assert c.post(path, json=config).json()["version"] == "1.1"
    assert c.post(path, json=config).status_code == 409
    assert c.get("/api/overview").json()["sources"][0]["pending"] == 1
    assert run()["mode"] == "full"
    current = c.get("/api/alerts?rule=R02").json()["items"][0]
    assert "7 分钟" in current["hint"] and "至少 2" in current["hint"]
    assert "至少 3" in c.get("/api/alerts/2").json()["hint"]
    assert c.post(path, json={**config, "version": "1.1", "enabled": False}).is_success
    assert run()["counts"]["R02"] == 0
    assert c.get("/api/alerts?rule=R02").json()["total"] == 0
    assert c.post(path, json={**config, "version": "1.2", "threshold": 100}).is_success
    assert run()["counts"]["R02"] == 0


def test_rule_reanalysis_preserves_linked_evidence(client):
    c = client
    upload(c)
    c.post("/api/analyses", json=SOURCE).raise_for_status()
    old = c.get("/api/alerts?rule=R02").json()["items"][0]
    case = c.post(
        "/api/cases",
        json={
            "title": "下载请求",
            "owner": "team",
            "reason": "审核",
            "author": "staff",
            "alert_ids": [old["id"]],
        },
    ).json()
    c.post(
        "/api/rules/R02",
        json={"version": "1.0", "threshold": 10, "minutes": 10, "enabled": True},
    ).raise_for_status()
    job = c.post("/api/jobs", json=SOURCE).json()
    result = wait(c, job["id"])["result"]
    assert result["rule_versions"]["R02"] == "1.1"
    assert result["mode"] == "full" and result["counts"]["R02"] == 0
    saved = c.get(f"/api/cases/{case['id']}").json()
    assert saved["events"] == case["events"]
    assert saved["alerts"][0]["version"] == "1.0"
    assert not saved["alerts"][0]["current"]
    assert "R02 v1.0" in c.get(f"/api/cases/{case['id']}/report.html").text


def test_job_is_async_and_rollback(client, monkeypatch):
    c = client
    upload(c)
    started = threading.Event()
    release = threading.Event()

    def abort(db, *args, **kwargs):
        db.run("UPDATE imports SET analyzed=1")
        started.set()
        assert release.wait(5)
        raise RuntimeError("never return to client")

    with monkeypatch.context() as patch:
        patch.setattr(jobs, "analyze", abort)
        response = c.post("/api/jobs", json=SOURCE)
        try:
            assert response.status_code == 202
            assert started.wait(3)
            assert c.get("/api/jobs/1").json()["state"] == "running"
            assert c.post("/api/jobs", json=SOURCE).status_code == 409
            assert c.get("/api/imports").json()[0]["analyzed"] == 0
        finally:
            release.set()
        failed = wait(c, 1)
        assert failed["state"] == "failed" and "never return" not in failed["error"]
        assert c.get("/api/imports").json()[0]["analyzed"] == 0
    assert c.post("/api/jobs", json=SOURCE).status_code == 202
    assert wait(c, 2)["result"]["added"] == 3
    assert c.get("/api/jobs").json()[0]["actor"] == "值班员"


def test_recover_pending_and_recheck_role(client):
    upload(client)
    engine = client.app.state.engine
    with transaction(engine, True) as db:
        db.run(
            "INSERT INTO jobs(source,full,actor,state,created) VALUES('demo',0,'removed','running','before')"
        )
    assert client.post("/api/jobs", json=SOURCE).status_code == 409
    pool = jobs.start_worker(engine)
    pool.shutdown()
    assert wait(client, 1)["state"] == "failed"
    with transaction(engine, True) as db:
        db.run(
            "INSERT INTO jobs(source,full,actor,state,created) VALUES('demo',0,'值班员','queued','before')"
        )
    jobs.start_worker(engine).shutdown()
    assert wait(client, 2)["state"] == "done"
