import re

from sqlalchemy import event

from app import bulk
from app.db import transaction
from app.ingest import HEADER
from app.main import ROOT

SIGN = {"author": "分析员", "reason": "核对演练"}
CREATE = {**SIGN, "owner": "值班员", "title": "定位 OBJ-4201", "alert_ids": [1]}


def upload(client, data):
    return client.post(
        "/api/imports",
        data={"source": "demo", "timezone": "UTC"},
        files={"file": ("demo.csv", data)},
    )


def sample(n):
    # Reverse insertion order, tied timestamps, and a repeated object after alias eviction.
    lines = [",".join(HEADER)]
    for i in reversed(range(n)):
        obj = 0 if i == n - 1 else i
        lines.append(
            f"E{i:05},2026-11-01 10:00:00,bench-user,DOWNLOAD,SUCCESS,obj-{obj},192.0.2.10,,"
        )
    return "\n".join(lines).encode()


def create_case(c, data):
    assert upload(c, data).is_success
    assert c.post("/api/analyses", json={"source": "demo"}).is_success
    return c.post("/api/cases", json=CREATE).json()


def test_deep_page_citations_and_duplicate_provenance(client):
    c = client
    data = sample(503)
    case = create_case(c, data)
    assert case["event_total"] == 503 and len(case["events"]) == 50
    assert upload(c, data).json()["duplicates"] == 503
    for path in ("/api/alerts/1", "/api/cases/1"):
        assert c.get(path + "?page=0").status_code == 422
        assert c.get(path + "?size=201").status_code == 422
        assert c.get(path + "?page=4&size=200").json()["events"] == []
        last = c.get(path + "?page=3&size=200").json()
        assert (
            last["event_total"] == 503
            and last["event_page"] == 3
            and last["event_size"] == 200
        )
        assert [e["source_event_id"] for e in last["events"]] == [
            f"E{i:05}" for i in range(400, 503)
        ]
        assert [r["row_no"] for r in last["events"][-1]["refs"]] == [2, 2]
    result = c.post(
        "/api/cases/1/entries?page=11",
        json={"author": "A", "kind": "笔记", "content": "核对", "event_id": 1},
    ).json()
    assert result["event_page"] == 11
    assert c.get("/api/cases/1").json()["entries"][-1]["source_event_id"] == "E00502"
    assert "事件 E00502" in c.get("/api/cases/1/report.md").text


def test_streamed_reports_cover_all_pages_and_redact_late_values(client):
    c = client
    create_case(c, sample(4203))
    preview = c.get("/api/cases/1/report.md?preview=true").text
    assert "仅预览前 50 条" in preview and preview.count("DOWNLOAD") == 50
    for ext in ("md", "html"):
        result = c.get("/api/cases/1/report." + ext)
        assert "content-length" not in result.headers
        text = result.text
        assert "定位 〔隐去〕" in text and "OBJ-4201" not in text
        assert "4202 个不同对象" in text and "bench-user" not in text
        assert re.findall(r"E\d{5}", text.split("DOWNLOAD", 1)[0])[-1] == "E00000"
        assert re.findall(r"E\d{5}", text)[-4203:] == [f"E{i:05}" for i in range(4203)]
        assert "对象1" in text.split("E04202")[-1] and "对象4203" not in text


def test_link_rebuilds_positions_atomically(client):
    c = client
    case = create_case(c, (ROOT / "examples/vsec-demo.csv").read_bytes())
    assert case["event_total"] == 6
    path = "/api/cases/1/alerts"
    assert c.post(path, json={**SIGN, "alert_ids": [2, 1]}).status_code == 409
    assert c.get("/api/cases/1").json()["event_total"] == 6
    updated = c.post(path, json={**SIGN, "alert_ids": [2]}).json()
    assert updated["event_total"] == 10
    assert c.get("/api/cases/1?page=10&size=1").json()["events"][0]["has_login"] == 1
    assert [
        c.get(f"/api/cases/1?page={i}&size=1").json()["events"][0]["id"]
        for i in range(1, 11)
    ] == [e["id"] for e in updated["events"]]


def test_backfill_deduplicates_existing_case_and_keeps_trigger_role(tmp_path):
    from io import BytesIO

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine

    from app.batches import import_file
    from app.cases import detail
    from app.db import database
    from app.evidence import rebuild_timeline

    config = Config()
    config.set_main_option("script_location", str(ROOT / "backend/migrations"))
    engine = create_engine("sqlite:///" + (tmp_path / "seclog.db").as_posix())
    try:
        with engine.begin() as conn:
            config.attributes["connection"] = conn
            command.upgrade(config, "005")
        import_file(engine, tmp_path, BytesIO(sample(53)), "demo", "UTC")
        with transaction(engine, True) as db:
            db.run("""INSERT INTO alerts(source,rule,version,group_key,start_at,end_at,trigger_id,triggered_at,severity,fingerprint,snapshot)
                VALUES('demo','R02','1.0','bench-user','start','end','E00002','stamp','高','legacy','original')""")
            db.run(
                "INSERT INTO alert_events(alert_id,event_id,role) SELECT 1,id,'触发' FROM events"
            )
            db.run(
                """INSERT INTO cases(title,owner,source,created_at) VALUES ('legacy','test','demo','2026-11-01')"""
            )
            db.run("INSERT INTO case_alerts VALUES(1,1)")
            db.run("""INSERT INTO alerts(source,rule,version,group_key,start_at,end_at,trigger_id,triggered_at,severity,fingerprint,snapshot,current)
                SELECT source,rule,version,group_key,start_at,end_at,trigger_id,triggered_at,severity,fingerprint,'old',0 FROM alerts WHERE id=1""")
            db.run("INSERT INTO case_alerts VALUES(1,2)")
            db.run(
                "INSERT INTO alert_events(alert_id,event_id,role) VALUES(2,1,'上下文')"
            )
    finally:
        engine.dispose()
    engine = database(tmp_path)
    try:
        with transaction(engine, True) as db:
            case = detail(1, db, 2)
            assert case["event_total"] == 53
            last = case["events"][-1]
            assert last["role"] == "触发" and set(last["alert_ids"].split(",")) == {
                "1",
                "2",
            }
            rebuild_timeline(db, 1)
            assert case == detail(1, db, 2)
            assert not db.rows("PRAGMA foreign_key_check")
    finally:
        engine.dispose()


def test_deferred_indexes_restore_on_failure_and_skip_append(client, monkeypatch):
    engine = client.app.state.engine
    monkeypatch.setattr(bulk, "MIN_BYTES", 0)
    changes = []

    @event.listens_for(engine, "before_cursor_execute")
    def trace(conn, cursor, statement, parameters, context, many):
        if statement.startswith("DROP INDEX"):
            changes.append(statement)

    def indexes():
        with transaction(engine) as db:
            return dict(
                db.run("SELECT name,sql FROM sqlite_master WHERE type='index'").all()
            )

    with transaction(engine, True) as db:
        db.run("CREATE INDEX user_index ON events(kind)")
    before = indexes()
    assert upload(client, b"bad header").status_code == 422
    assert "DROP INDEX detection_order" in changes
    assert "DROP INDEX user_index" not in changes
    assert indexes() == before and client.get("/api/imports").json() == []
    changes.clear()
    assert upload(client, sample(501)).json()["added"] == 501
    assert changes and indexes() == before
    changes.clear()
    assert upload(client, sample(501)).json()["duplicates"] == 501
    assert not changes and indexes() == before
