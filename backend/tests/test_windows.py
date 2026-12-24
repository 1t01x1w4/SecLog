import hashlib
from io import BytesIO
from zipfile import ZipFile

import pytest

from app.main import ROOT
from app.windows import parse_windows

EX = ROOT / "examples"
XML = (EX / "windows-security.xml").read_bytes()
EVTX = (EX / "windows-demo.evtx").read_bytes()
SSH = (EX / "linked-ssh.txt").read_bytes()
AUDIT = (EX / "gateway-audit.csv").read_bytes()
NGINX = (EX / "nginx-demo.jsonl").read_bytes()
FIRST = XML[XML.index(b"<Event>") : XML.index(b"</Event>") + 8]


def upload(c, data, kind="windows", source="demo"):
    fields = {"kind": kind, "source": source}
    if kind in ("linux", "audit"):
        fields["timezone"] = "Asia/Shanghai"
    r = c.post("/api/imports", data=fields, files={"file": ("data", data)})
    assert r.status_code == 200, r.text
    return r.json()


def analyze(c):
    r = c.post("/api/analyses", json={"source": "demo"})
    assert r.status_code == 200, r.text
    return r.json()


def create(c, alerts):
    r = c.post(
        "/api/cases",
        json={
            "title": "核对 NODE-A.LAB backup U-A",
            "reason": "核对 jump-01",
            "owner": "复核员",
            "author": "值班员",
            "alert_ids": alerts,
        },
    )
    assert r.status_code == 200, r.text
    return r.json()


def test_binary_equivalence_and_rule(client):
    c = client
    batch = upload(c, EVTX)
    assert (batch["added"], batch["ignored"], batch["timezone"]) == (10, 1, "UTC")
    assert c.get("/api/imports/1/integrity").json()["status"] == "verified"
    assert c.get("/api/imports/1/issues").json()[0]["row_no"] == 11
    assert upload(c, XML)["duplicates"] == 10
    assert upload(c, FIRST.replace(b"51000", b"51001"))["conflicts"] == 1
    assert upload(c, FIRST.replace(b"node-a", b"node-c"))["added"] == 1
    rows = c.get(
        "/api/events?kind=windows&host=NODE-A.LAB&event_code=4625&logon_type=10"
    ).json()
    assert rows["total"] == 5
    first = rows["items"][-1]
    assert (first["observed_ip"], first["remote_port"], first["failure_status"]) == (
        "192.0.2.10",
        51000,
        "0xc000006d",
    )
    assert (
        c.get("/api/events?kind=windows&logon_type=2").json()["items"][0]["observed_ip"]
        == ""
    )
    assert analyze(c)["counts"] == {"R01": 0, "R02": 0, "R03": 0, "R05": 1}
    assert analyze(c)["added"] == 0
    events = c.get("/api/alerts/1").json()["events"]
    assert [e["record_id"] for e in events] == [
        "800",
        "801",
        "803",
        "804",
        "805",
        "808",
    ]
    assert all(
        len(e["refs"]) == 2 and not e["peers"] and not e["gateway"] for e in events
    )
    assert events[-1]["role"] == "上下文" and events[-1]["event_code"] == 4624
    assert events[-1]["refs"][0]["row_no"] == 9


@pytest.mark.parametrize(
    "name,data",
    [
        ("dtd", b"<!DOCTYPE Events>" + XML),
        ("malformed", b"<Events>" + FIRST * 501),
        ("bad root", b"<Log/>"),
        ("binary", EVTX[:100]),
        ("short chunk", EVTX[:-1]),
        ("header checksum", EVTX[:124] + bytes(4) + EVTX[128:]),
        ("chunk checksum", EVTX[:5700] + bytes(200) + EVTX[5900:]),
        ("deep", b"<Events><Event>" + b"<Data>" * 20),
    ],
    ids=lambda x: x if isinstance(x, str) else "input",
)
def test_invalid_batch_rollback(client, tmp_path, name, data):
    response = client.post(
        "/api/imports",
        data={"source": "demo", "kind": "windows"},
        files={"file": (name, data)},
    )
    assert response.status_code == 422
    assert client.get("/api/imports").json() == []
    assert client.get("/api/events").json()["total"] == 0
    assert not list(tmp_path.glob("*.log"))


def test_field_validation_and_filtering():
    for bad in (
        FIRST.replace(b"51000", b"65536"),
        FIRST.replace(b'Z"', b'"'),
        FIRST.replace(b"IpPort", b"IpAddress"),
        FIRST.replace(b"TargetUserName", b"Other"),
        FIRST.replace(b"::ffff:192.0.2.10", b"unavailable"),
    ):
        assert next(parse_windows(BytesIO(bad)))[2]
    for ignored in (
        FIRST.replace(b"Security-Auditing", b"Other"),
        FIRST.replace(b">Security<", b">System<"),
    ):
        assert next(parse_windows(BytesIO(ignored))) == (1, None, None)
    shifted = FIRST.replace(b"00:58:00.0000000Z", b"08:58:00+08:00")
    assert (
        next(parse_windows(BytesIO(shifted)))[1]
        == next(parse_windows(BytesIO(FIRST)))[1]
    )


@pytest.mark.parametrize(
    "address", [b"127.0.0.1", b"::1", b"fe80::1", b"0.0.0.0", b"-"]
)
def test_non_remote_addresses(client, address):
    data = XML.replace(b"::ffff:", b"").replace(b"192.0.2.10", address)
    assert upload(client, data)["added"] == 10
    assert analyze(client)["counts"]["R05"] == 0


def test_window_boundaries_and_scope(client):
    c = client
    upload(c, XML.replace(b"00:58:00", b"00:54:20"))
    assert analyze(c)["counts"]["R05"] == 0
    upload(c, FIRST, source="outside")
    upload(c, FIRST.replace(b">800<", b">900<").replace(b">10<", b">3<"))
    assert analyze(c)["counts"]["R05"] == 0
    upload(c, FIRST.replace(b">800<", b">901<").replace(b"00:58:00", b"00:54:21"))
    # At :10 the extra record makes five. At :20 the left boundary
    # drops 800, so 805 brings the count back up to five.
    assert analyze(c)["counts"]["R05"] == 2
    assert [
        r["record_id"]
        for r in c.get("/api/alerts/2").json()["events"]
        if r["role"] == "触发"
    ] == ["901", "801", "803", "804", "805"]


def test_four_sources_and_snapshot(client):
    c = client
    upload(c, XML)
    upload(c, AUDIT, "audit", source="other")
    assert analyze(c)["events_with_peers"] == 0
    create(c, [1])
    upload(c, AUDIT, "audit")
    upload(c, NGINX, "nginx")
    upload(c, SSH, "linux")
    result = analyze(c)
    assert result["added"] == 2 and result["superseded"] == 1
    assert result["correlations"]["matched"] == 3
    assert analyze(c)["added"] == 0
    old = c.get("/api/cases/1").json()
    assert not old["alerts"][0]["current"] and all(
        not e["peers"] for e in old["events"]
    )
    assert "跨源候选" not in c.get("/api/cases/1/report.md").text
    historical = c.get("/api/cases/1/report.html").text
    assert "跨源候选" not in historical and "重算前快照" in historical
    windows = c.get("/api/alerts/2").json()["events"]
    first = windows[0]["peers"]
    assert len(first) == 1 and first[0]["total"] == 1
    assert first[0]["events"][0]["delta_seconds"] == 120
    groups = {g["kind"]: g for g in windows[-1]["peers"]}
    assert groups["audit"]["total"] == 7
    assert [r["delta_seconds"] for r in groups["audit"]["events"]] == [10, 20, 30]
    assert groups["linux"]["events"][0]["host"] == "jump-01"
    assert groups["linux"]["alert_id"] == 2
    assert not c.get("/api/events?host=jump-02").json()["items"][0]["peers"]
    assert not c.get("/api/events?kind=windows&logon_type=2").json()["items"][0][
        "peers"
    ]
    audit = c.get("/api/events?source=demo&request_id=req-501").json()["items"][0]
    assert audit["gateway"][0]["state"] == "matched"
    assert {g["kind"] for g in audit["peers"]} == {"linux", "windows"}
    create(c, [2, 3])
    report = c.get("/api/cases/2/report.md").text
    html = c.get("/api/cases/2/report.html").text
    with ZipFile(BytesIO(c.get("/api/cases/2/report.zip").content)) as z:
        assert set(z.namelist()) == {
            "index.html",
            "events-1.html",
            "gateway-1.html",
            "windows_rows-1.html",
            "peer_rows-1.html",
        }
        pages = []
        for name in z.namelist():
            page = z.read(name).decode()
            assert (
                "<script" not in page
                and "192.0.2.10" not in page
                and "node-a.lab" not in page
            )
            pages.append(page)
        paged = "".join(pages)
        assert "0xc000006d" in z.read("windows_rows-1.html").decode()
        assert "请求级匹配" in z.read("gateway-1.html").decode()
    assert "Windows 安全事件" in html and "Nginx 网关证据" in html
    assert "跨源候选" in html and "0xc000006d" in html
    for value in (
        "Windows 登录失败 5 次，成功 1 次",
        "跨源候选",
        "请求级匹配",
        "共 12 条事件",
        "4625",
        "0xc000006d",
        "不能据此确认",
    ):
        assert value in report
    for data in (XML, NGINX, AUDIT, SSH):
        assert hashlib.sha256(data).hexdigest() in report
        assert hashlib.sha256(data).hexdigest() in html
        assert hashlib.sha256(data).hexdigest() in paged
    for raw in (
        "node-a.lab",
        "backup",
        "lab",
        "192.0.2.10",
        "jump-01",
        "u-a",
        "req-501",
    ):
        assert (
            raw not in report.lower()
            and raw not in html.lower()
            and raw not in paged.lower()
        )
