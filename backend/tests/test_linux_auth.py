import hashlib
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from app.linux_auth import parse_linux
from app.main import ROOT, create_app

DATA = (ROOT / "examples/linux-auth.txt").read_bytes()
FAIL = DATA.splitlines()[1]


@pytest.fixture
def client(tmp_path):
    with TestClient(
        create_app(tmp_path), base_url="http://localhost", headers={"X-SecLog": "1"}
    ) as c:
        yield c


def upload(c, data=DATA, year=2026, source="demo"):
    form = {"kind": "linux", "source": source, "timezone": "Asia/Shanghai"}
    if year is not None:
        form["year"] = str(year)
    return c.post("/api/imports", data=form, files={"file": ("auth.log", data)})


def run(c):
    return c.post("/api/analyses", json={"source": "demo"}).json()


def test_linux_fixture(client):
    c = client
    batch = upload(c).json()
    assert [
        batch[k] for k in ("added", "duplicates", "ignored", "rejected", "log_year")
    ] == [9, 0, 2, 0, 2026]
    assert [r["row_no"] for r in c.get("/api/imports/1/issues").json()] == [1, 10]
    assert upload(c).json()["duplicates"] == 9
    assert c.get("/api/events?kind=linux&host=BASTION-B").json()["total"] == 2
    assert c.get("/api/events?kind=linux&ip=2001:db8::10").json()["total"] == 1
    result = run(c)
    assert result["counts"] == {"R01": 0, "R02": 0, "R03": 0, "R04": 1}
    assert sum(result["correlations"].values()) == 0
    assert run(c)["added"] == 0
    a = c.get("/api/alerts/1").json()
    assert a["group_key"] == "bastion-a / 192.0.2.42"
    rows = a["events"]
    assert [e["refs"][0]["row_no"] for e in rows] == [2, 3, 5, 6, 7, 9]
    assert all(len(e["refs"]) == 2 and not e["gateway"] for e in rows)
    assert rows[0]["invalid_user"] and rows[0]["remote_port"] == 50001
    assert rows[-1]["role"] == "上下文" and rows[-1]["auth_method"] == "publickey"
    assert "ExampleSyntheticOnly" not in str(rows)


def test_ssh_report(client):
    c = client
    upload(c)
    run(c)
    create = {
        "author": "分析员",
        "reason": "同一主机重复失败",
        "owner": "值班员",
        "title": "核对 bastion-a demo-ops",
        "alert_ids": [1],
    }
    assert c.post("/api/cases", json=create).status_code == 200
    report = c.get("/api/cases/1/report.md").text
    assert "认证失败 5 次，成功 1 次" in report and "仅作上下文" in report
    assert "2026-11-13T01:04:00" in report and "publickey" in report
    assert hashlib.sha256(DATA).hexdigest() in report
    for token in (
        "bastion-a",
        "demo-ops",
        "192.0.2.42",
        "demo-backup",
        "应用接受",
        "Nginx",
        "ExampleSyntheticOnly",
    ):
        assert token not in report


def test_missing_year_rollback(client, tmp_path):
    data = b"\n".join(
        [FAIL.replace(b"Nov 13 09:00:00", b"2026-11-13T09:00:00+08:00")] * 501 + [FAIL]
    )
    response = upload(client, data, year=None)
    assert response.status_code == 422 and "年份" in response.json()["detail"]
    assert client.get("/api/imports").json() == []
    assert client.get("/api/events").json()["total"] == 0
    assert not list(tmp_path.glob("*.log"))


def test_iso_and_malformed(client):
    line = b"2026-11-13T01:00:00.123Z node-1 sshd-session[123]: Accepted publickey for demo from 2001:db8::10 port 65535 ssh2"
    rows = [
        line,
        line.replace(b"65535", b"65536"),
        line.replace(b"2001:db8", b"xyz"),
        b"\xff",
        b"not a log",
        b"x" * 16385,
    ]
    result = upload(client, b"\n".join(rows), year=None).json()
    assert result["added"] == 1 and result["rejected"] == 5
    event = client.get("/api/events").json()["items"][0]
    assert event["observed_local"].startswith("2026-11-13 09:00:00.123")
    assert event["occurred_at_utc"] == "2026-11-13T01:00:00.123000+00:00"


@pytest.mark.parametrize(
    "stamp", [b"Mar  8 02:30:00", b"Nov  1 01:30:00", b"Feb 29 09:00:00"]
)
def test_time_rejections(stamp):
    _, event, reason = next(
        parse_linux(
            BytesIO(FAIL.replace(b"Nov 13 09:00:00", stamp)), "America/New_York", 2026
        )
    )
    assert event is None and "时间" in reason


def test_ssh_window_and_isolation(client):
    c = client
    assert upload(c, b"\n".join([FAIL] * 4)).json()["added"] == 4
    assert upload(c, FAIL, source="other").json()["added"] == 1
    assert upload(c, FAIL, year=2025).json()["added"] == 1
    assert upload(c, FAIL.replace(b"09:00:00", b"09:05:00")).json()["added"] == 1
    assert run(c)["counts"]["R04"] == 0
    upload(c, FAIL.replace(b"09:00:00", b"09:04:59"))
    assert run(c)["counts"]["R04"] == 1


def test_mixed_sources(client):
    c = client
    upload(c)
    audit = (ROOT / "examples/vsec-demo.csv").read_bytes()
    c.post(
        "/api/imports",
        data={"source": "demo", "timezone": "UTC"},
        files={"file": ("sample.csv", audit)},
    ).raise_for_status()
    result = run(c)
    assert result["counts"] == {"R01": 1, "R02": 1, "R03": 1, "R04": 1}
    assert result["correlations"]["unmatched"] == 18
    assert c.get("/api/events?kind=audit").json()["total"] == 18
    create = {
        "author": "值班员",
        "owner": "分析员",
        "reason": "多源对照",
        "title": "复核",
        "alert_ids": [1, 4],
    }
    c.post("/api/cases", json=create).raise_for_status()
    report = c.get("/api/cases/1/report.md").text
    assert (
        "应用账号" in report and "SSH账号" in report and "时间统一展示为 UTC" in report
    )
