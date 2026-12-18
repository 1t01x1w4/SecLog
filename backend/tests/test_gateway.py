import hashlib
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from app.main import ROOT, create_app
from app.nginx import parse_access

EX = ROOT / "examples"
APP = (EX / "gateway-audit.csv").read_bytes()
NGINX = (EX / "nginx-demo.jsonl").read_bytes()
LEGACY = (EX / "vsec-demo.csv").read_bytes()
COMBINED = (EX / "nginx-combined.txt").read_bytes()


@pytest.fixture
def client(tmp_path):
    with TestClient(
        create_app(tmp_path), base_url="http://localhost", headers={"X-SecLog": "1"}
    ) as c:
        yield c


def upload(c, data, source="demo", kind="nginx"):
    fields = {"kind": kind, "source": source}
    if kind == "audit":
        fields["timezone"] = "Asia/Shanghai"
    r = c.post("/api/imports", data=fields, files={"file": ("file.log", data)})
    assert r.status_code == 200, r.text
    return r.json()


def run(c):
    return c.post("/api/analyses", json={"source": "demo"}).json()


def create(c):
    response = c.post(
        "/api/cases",
        json={
            "author": "值班员",
            "reason": "核对网关",
            "title": "调查 req-501",
            "owner": "复核员",
            "alert_ids": [1],
        },
    )
    assert response.status_code == 200
    return response.json()


def events(c):
    return {
        row["source_event_id"]: row["gateway"]
        for row in c.get("/api/events?source=demo").json()["items"]
    }


def test_pair_and_report(client):
    c = client
    assert upload(c, NGINX)["added"] == 7
    assert upload(c, APP, kind="audit")["added"] == 7
    result = run(c)
    assert result["counts"] == {"R01": 0, "R02": 1, "R03": 0}
    assert result["correlations"] == {
        "matched": 3,
        "candidate": 2,
        "conflict": 1,
        "unmatched": 1,
    }
    rows = events(c)
    assert [rows[str(i)][0]["requests"][0]["status"] for i in range(501, 504)] == [
        200,
        206,
        502,
    ]
    assert rows["502"][0]["requests"][0]["delta_seconds"] == 1
    for n in ["504", "505"]:
        assert rows[n][0]["state"] == "candidate"
        assert [r["row_no"] for r in rows[n][0]["requests"]] == [4, 5]
    assert rows["506"][0]["state"] == "conflict"
    assert not rows["507"]
    assert upload(c, NGINX)["duplicates"] == 7
    assert run(c)["added"] == 0
    gateway = c.get("/api/gateway?status=206").json()
    assert gateway["total"] == 1 and len(gateway["items"][0]["refs"]) == 2
    case = create(c)
    assert len(case["events"]) == 6
    report = c.get("/api/cases/1/report.md").text
    for required in [
        "请求级匹配",
        "候选",
        "冲突",
        "部分内容",
        "502",
        "错误页",
        "不能证明",
        hashlib.sha256(APP).hexdigest(),
        hashlib.sha256(NGINX).hexdigest(),
    ]:
        assert required in report
    for hidden in ["req-", "192.0.2.", "V-99", "U-A", "exercise-A"]:
        assert hidden not in report


def test_combined_scope_and_history(client):
    c = client
    upload(c, LEGACY, kind="audit")
    upload(c, COMBINED, source="other")
    assert run(c)["correlations"]["candidate"] == 0
    assert not events(c)["107"]
    data = COMBINED.replace(b"/download ", b"/download?private=hidden ")
    upload(c, data)
    assert run(c)["correlations"]["candidate"] == 2
    assert "hidden" not in c.get("/api/gateway").text
    assert events(c)["107"][0]["state"] == "candidate"
    assert not events(c)["108"]
    assert upload(c, LEGACY, kind="audit")["duplicates"] == 18


def test_late_duplicate_id_preserves_case(client):
    c = client
    upload(c, APP, kind="audit")
    upload(c, NGINX)
    run(c)
    before = create(c)["events"]
    upload(c, NGINX.splitlines()[0].replace(b"8192", b"9000"))
    assert run(c)["superseded"] == 1
    assert events(c)["501"][0]["state"] == "conflict"
    old = c.get("/api/cases/1").json()
    assert old["events"] == before and not old["alerts"][0]["current"]
    assert run(c)["added"] == 0
    new = c.post(
        "/api/cases/1/alerts",
        json={"author": "分析员", "reason": "迟到日志", "alert_ids": [2]},
    ).json()
    assert [r["state"] for r in new["events"][0]["gateway"]] == ["matched", "conflict"]


def test_integrity(client, tmp_path):
    c = client
    upload(c, NGINX)
    path = next(tmp_path.glob("*.log"))
    url = "/api/imports/1/integrity"
    assert c.get(url).json()["status"] == "verified"
    path.write_bytes(b"changed")
    assert c.get(url).json()["status"] == "changed"
    path.unlink()
    assert c.get(url).json()["status"] == "unavailable"


def test_duplicate_app_id_and_cap(client):
    c = client
    upload(c, APP.replace(b"req-502", b"req-501"), kind="audit")
    first = NGINX.splitlines()[0]
    shared = NGINX.splitlines()[3]
    upload(c, b"\n".join([first] + [shared] * 10))
    run(c)
    links = events(c)
    assert links["501"][0]["state"] == "conflict"
    assert links["504"][0]["total"] == 10
    assert len(links["504"][0]["requests"]) == 5


def test_legacy_schema_upgrade(tmp_path):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine

    from app.db import database

    config = Config()
    config.set_main_option("script_location", str(ROOT / "backend/migrations"))
    engine = create_engine("sqlite:///" + (tmp_path / "seclog.db").as_posix())
    with engine.begin() as conn:
        config.attributes["connection"] = conn
        command.upgrade(config, "001")
        conn.exec_driver_sql("""INSERT INTO imports(source,timezone,sha256,received_at,filename)
            VALUES('legacy','UTC','abc','2026-01-01','sample.csv')""")
    engine.dispose()
    engine = database(tmp_path)
    with engine.connect() as conn:
        assert (
            conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
            == "006"
        )
        assert conn.exec_driver_sql("SELECT source,kind FROM imports").one() == (
            "legacy",
            "audit",
        )
        assert not conn.exec_driver_sql("PRAGMA foreign_key_check").all()
    engine.dispose()


def test_validation_and_multiple_occurrences(client):
    c = client
    first = NGINX.splitlines()[0]
    data = b"\n".join(
        [
            first,
            first,
            b"invalid",
            first.replace(b"8192", b"-1"),
            first.replace(b"+08:00", b""),
            first.replace(b"200", b"999"),
            b"\xff",
            first.replace(b"req-501", b" bad"),
        ]
    )
    r = upload(c, data)
    assert r["added"] == 2 and r["rejected"] == 6
    assert upload(c, data)["duplicates"] == 2
    assert [x["row_no"] for x in c.get("/api/imports/1/issues").json()] == list(
        range(3, 9)
    )
    assert len(list(parse_access(BytesIO(COMBINED)))) == 2


def test_window_boundary_and_missing_id(client):
    c = client
    upload(c, APP, kind="audit")
    row = NGINX.splitlines()[0].replace(b"req-501", b"-")
    upload(
        c, b"\n".join(row.replace(b"00:02", suffix) for suffix in (b"00:05", b"00:06"))
    )
    run(c)
    link = events(c)["501"][0]
    assert link["state"] == "candidate" and link["total"] == 1
    upload(c, NGINX.splitlines()[0].replace(b"00:02", b"10:02"))
    run(c)
    assert events(c)["501"][0]["state"] == "conflict"
