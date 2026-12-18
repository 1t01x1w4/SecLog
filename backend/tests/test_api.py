import pytest
from fastapi.testclient import TestClient

from app.main import ROOT, create_app

DEMO = (ROOT / "examples/vsec-demo.csv").read_bytes()
SIGN = {"author": "分析员", "reason": "核对演练工单"}


@pytest.fixture
def client(tmp_path):
    with TestClient(
        create_app(tmp_path), base_url="http://localhost", headers={"X-SecLog": "1"}
    ) as c:
        yield c


def upload(c, data=DEMO, source="demo", tz="Asia/Shanghai"):
    return c.post(
        "/api/imports",
        data={"source": source, "timezone": tz},
        files={"file": ("../../bad.csv", data)},
    )


def run(c):
    return c.post("/api/analyses", json={"source": "demo"}).json()


def test_import(client, tmp_path):
    c = client
    assert upload(c, b"oops").status_code == 422
    assert upload(c, tz="Unknown").status_code == 422
    assert not list(tmp_path.glob("*.csv"))
    assert upload(c).json()["added"] == 18
    assert upload(c).json()["duplicates"] == 18
    assert upload(c, source="other").json()["added"] == 18
    assert upload(c, tz="UTC").status_code == 422
    bad = (
        DEMO.replace(b"192.0.2.10", b"192.0.2.11", 1).replace(b"09:00:40", b"09:71:40")
        + b"\nbad\n"
    )
    batch = upload(c, bad).json()
    assert batch["conflicts"] == 1 and batch["rejected"] >= 2
    assert c.get(f"/api/imports/{batch['id']}/issues").json()[0]["row_no"] == 2
    assert run(c)["added"] == 3 and run(c)["added"] == 0
    assert (
        c.get("/api/events?source=demo&user=U-A&action=download").json()["total"] == 4
    )
    r = c.get("/api/alerts/1").json()
    assert len(r["events"][0]["refs"]) == 2
    assert r["events"][-1]["role"] == "上下文"
    assert "DemoBrowser" not in str(r)


def test_flow(client):
    c = client
    upload(c)
    run(c)
    create = dict(**SIGN, title="调查 <img> U-A", owner="值班员", alert_ids=[1, 2])
    case = c.post("/api/cases", json=create).json()
    assert len(case["events"]) == 10
    assert c.post("/api/cases", json=create).status_code == 409
    assert len(c.get("/api/cases").json()) == 1

    def move(s):
        return c.post(
            "/api/cases/1/transitions", json=dict(**SIGN, status=s)
        ).status_code

    def note(kind, **fields):
        return c.post(
            "/api/cases/1/entries",
            json=dict(kind=kind, author="复核员", content="无法确认", **fields),
        ).status_code

    assert move("已关闭") == 409
    assert move("待补证") == 200
    assert note("笔记", event_id=18) == 404
    assert note("结论", event_id=1) == 200
    task = {
        "owner": "运维",
        "target": "网关",
        "approval": "待批准",
        "executed_at": "2026-11-11T00:00:00Z",
        "result": "已保存",
        "verification": "工单",
    }
    assert note("任务", task=task) == 409
    task["approval"] = "已批准"
    assert note("任务", task=task) == 200
    assert move("待复核") == 200 and move("已关闭") == 409
    assert note("复核") == 200 and move("已关闭") == 200
    assert note("笔记") == 409
    report = c.get("/api/cases/1/report.md").text
    assert "4 次下载请求，涉及 3 个不同对象" in report and "已保存" in report
    for hidden in ("192.0.2.10", "U-A", "<img>", "one.mp4", "DemoBrowser"):
        assert hidden not in report
    html = c.get("/api/cases/1/report.html")
    assert html.status_code == 200
    assert html.headers["content-type"].startswith("text/html")
    assert html.headers["content-disposition"] == 'attachment; filename="IR-001.html"'
    assert "调查 &lt;img&gt;" in html.text
    for value in (
        "4 次下载请求，涉及 3 个不同对象",
        "事件 101",
        "复核依据 工单",
        "已保存",
        "已关闭",
        "SHA-256",
        "default-src 'none'",
        "@media print",
    ):
        assert value in html.text
    for hidden in (
        "192.0.2.10",
        "U-A",
        "<img>",
        "one.mp4",
        "DemoBrowser",
        "<script",
        "<iframe",
    ):
        assert hidden not in html.text
    assert move("调查中") == 200 and move("待复核") == 200 and move("已关闭") == 409


def test_html_escapes_free_text(client):
    c = client
    assert c.get("/api/cases/999/report.html").status_code == 404
    upload(c)
    run(c)
    create = dict(**SIGN, title="调查 & 核实", owner="<值班员>", alert_ids=[1])
    c.post("/api/cases", json=create).raise_for_status()
    c.post(
        "/api/cases/1/entries",
        json={
            "author": "甲",
            "kind": "笔记",
            "content": "记录 <b>原文</b> & U-A user@example.org",
        },
    ).raise_for_status()
    html = c.get("/api/cases/1/report.html").text
    assert "调查 &amp; 核实" in html and "&lt;值班员&gt;" in html
    assert "记录 &lt;b&gt;原文&lt;/b&gt; &amp;" in html
    assert "user@example.org" not in html and "U-A" not in html


def test_approved(client):
    c = client
    upload(c, (ROOT / "examples/approved.csv").read_bytes())
    assert run(c)["counts"] == {"R01": 0, "R02": 1, "R03": 0}
    assert (
        c.post("/api/alerts/1/review", json=dict(**SIGN, status="正常业务")).status_code
        == 200
    )
    run(c)
    assert c.get("/api/alerts/1").json()["reviews"][0]["reason"] == SIGN["reason"]


def test_late(client):
    upload(client)
    run(client)
    upload(client, DEMO.replace(b"101,", b"100,", 1))
    assert run(client)["superseded"] == 1
    assert client.get("/api/alerts/1").json()["current"] == 0
    assert client.get("/api/alerts?history=true").json()["total"] == 4


def test_local(client):
    assert client.get("/api/events", headers={"host": "example.org"}).status_code == 400
    for h in [{"Origin": "https://example.org"}, {"X-SecLog": "0"}]:
        assert client.post("/api/analyses", headers=h).status_code == 403
    assert client.post("/api/analyses", content=b"a" * 32769).status_code == 413
    assert client.get("/api/events").headers["cache-control"] == "no-store"
