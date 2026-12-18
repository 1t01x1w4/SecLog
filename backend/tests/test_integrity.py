import hashlib
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from app import cases
from app.ingest import parse
from app.main import ROOT, create_app

DATA = (ROOT / "examples/vsec-demo.csv").read_bytes()
HEADER = DATA.splitlines()[0]


def upload(c, data=DATA):
    return c.post(
        "/api/imports",
        data={"source": "vsec-demo", "timezone": "Asia/Shanghai"},
        files={"file": ("sample.csv", data)},
    )


@pytest.mark.parametrize(
    "raw",
    [
        "2026-03-08 02:30:00",
        "2026-11-01 01:30:00",
        "bad",
        "2026-02-30 10:00:00",
        "2026-01-01 12:00:01Z",
    ],
)
def test_bad_or_ambiguous_time(raw):
    row = f"1,{raw},,LOGIN,FAIL,,192.0.2.1,,".encode()
    assert next(parse(BytesIO(HEADER + b"\n" + row), "America/New_York"))[1] is None


def test_row_isolation():
    good = DATA.splitlines()[1]
    data = b"\n".join(
        [HEADER, b'bad,"', b"\xff", b"X" * 17000, good.replace(b"LOGIN", b""), good]
    )
    rows = list(parse(BytesIO(data), "Asia/Shanghai"))
    assert [no for no, e, _ in rows if not e] == [2, 3, 4, 5]
    assert rows[-1][1]["occurred_at_utc"] == "2026-11-10T01:00:00.000000+00:00"


@pytest.fixture
def client(tmp_path):
    with TestClient(
        create_app(tmp_path), base_url="http://127.0.0.1", headers={"X-SecLog": "1"}
    ) as c:
        yield c


def test_file_limits_and_digest(client, tmp_path):
    assert upload(client, b"X" * (20 * 1024**2 + 1)).status_code in (413, 422)
    assert not list(tmp_path.glob("*.csv"))
    row = DATA.splitlines()[1]
    data = b"\n".join([HEADER, row, row, row.replace(b"FAIL", b"SUCCESS")])
    r = upload(client, data).json()
    assert [r["added"], r["duplicates"], r["conflicts"]] == [1, 1, 1]
    assert (
        r["sha256"]
        == hashlib.sha256(next(tmp_path.glob("*.csv")).read_bytes()).hexdigest()
    )


def test_snapshot_and_manual_link(client, monkeypatch):
    monkeypatch.setattr(cases, "now", lambda: "2026-11-10T07:00:00+00:00")
    c = client
    upload(c)
    c.post("/api/analyses", json={"source": "vsec-demo"})
    link = {"alert_ids": [1, 2], "author": "值班员", "reason": "核对来源与授权范围"}
    c.post("/api/cases", json=dict(**link, title="集中登录失败与下载", owner="值班员"))
    before = c.get("/api/cases/1/report.md").text
    assert before == (ROOT / "backend/tests/expected.md").read_text(encoding="utf8")
    upload(c, DATA.replace(b"101,", b"100,", 1))
    c.post("/api/analyses", json={"source": "vsec-demo"})
    snapshot = c.get("/api/cases/1").json()
    assert not snapshot["alerts"][0]["current"] and len(snapshot["events"]) == 10
    assert "重算前快照" in c.get("/api/cases/1/report.md").text
    link["alert_ids"] = [4]
    assert len(c.post("/api/cases/1/alerts", json=link).json()["events"]) == 11
    assert (
        c.post(
            "/api/alerts/3/review",
            json={"author": "A", "reason": "  ", "status": "正常业务"},
        ).status_code
        == 422
    )
