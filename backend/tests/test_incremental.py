from io import BytesIO

import pytest

from app import analysis, peers
from app.batches import analyze, import_file
from app.db import database, transaction
from app.ingest import HEADER, digest
from app.main import ROOT

EX = ROOT / "examples"
APP = (EX / "gateway-audit.csv").read_bytes()
NGINX = (EX / "nginx-demo.jsonl").read_bytes()


@pytest.fixture
def store(tmp_path):
    engine = database(tmp_path)
    try:
        yield engine, tmp_path
    finally:
        engine.dispose()


def upload(store, data, kind="audit", source="demo"):
    engine, root = store
    return import_file(engine, root, BytesIO(data), source, "Asia/Shanghai", kind)


def run(store, **kwargs):
    with transaction(store[0], True) as db:
        return analyze(db, "demo", **kwargs)


def projections(store):
    with transaction(store[0]) as db:
        return (
            list(db.run("SELECT id,correlation,peers FROM events ORDER BY id")),
            list(
                db.run(
                    "SELECT id,fingerprint,snapshot FROM alerts WHERE current=1 ORDER BY id"
                )
            ),
            list(db.run("SELECT * FROM analysis_state ORDER BY source")),
        )


def compare_rebuild(store, result):
    before = projections(store)
    rebuilt = run(store, full=True)
    assert rebuilt["mode"] == "full"
    assert rebuilt["added"] == rebuilt["superseded"] == 0
    assert projections(store) == before
    for key in ("counts", "correlations", "events_with_peers"):
        assert result[key] == rebuilt[key]


def test_late_request_across_time_and_source(store):
    upload(store, APP)
    upload(store, NGINX, "nginx")
    assert run(store)["mode"] == "full"
    upload(store, APP)
    upload(store, APP, source="elsewhere")
    same = run(store)
    assert same["mode"] == "unchanged" and same["scanned"] == 0
    header, first, *_ = APP.splitlines()
    late = first.replace(b"501,", b"900,", 1).replace(b"09:00:00", b"19:00:00")
    upload(store, header + b"\n" + late)
    result = run(store)
    assert result["scanned"] == 2
    assert result["correlations"]["conflict"] == 3
    assert result["superseded"] == 1
    compare_rebuild(store, result)


def test_small_pages_dense_halo_and_legacy_backfill(store, monkeypatch):
    monkeypatch.setattr(analysis, "PAGE_SIZE", 2)
    upload(store, APP)
    upload(store, NGINX, "nginx")
    upload(store, (EX / "windows-security.xml").read_bytes(), "windows")
    with transaction(store[0], True) as db:
        db.run("UPDATE events SET detector=NULL,rule_group=NULL,peer_ip=NULL")
    run(store)
    upload(store, (EX / "linked-ssh.txt").read_bytes(), "linux")
    result = run(store)
    assert result["mode"] == "incremental"
    assert result["events_with_peers"] == 17
    monkeypatch.setattr(peers, "HALO_LIMIT", 1)
    monkeypatch.setattr(analysis, "PAGE_SIZE", 1)
    compare_rebuild(store, result)
    monkeypatch.setattr(analysis, "REVISION", "next")
    assert run(store)["mode"] == "full"


def test_failure_does_not_advance_checkpoint(store, monkeypatch):
    upload(store, APP)
    run(store)
    upload(store, NGINX, "nginx")
    before = projections(store)

    def abort(*args):
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(analysis, "save_alerts", abort)
        with pytest.raises(RuntimeError, match="interrupted"):
            run(store)
    assert projections(store) == before
    result = run(store)
    assert result["correlations"]["matched"] == 3
    compare_rebuild(store, result)


def test_large_evidence_and_late_rearm(store, monkeypatch):
    monkeypatch.setattr(analysis, "PAGE_SIZE", 17)
    header = ",".join(HEADER)

    def event(i, stamp):
        return f"{i:05},2026-11-12 {stamp},U-A,DOWNLOAD,SUCCESS,V-{i % 4},192.0.2.10,,"

    rows = [event(i, "09:00:00") for i in range(1300)]
    upload(store, "\n".join([header, *rows]).encode())
    result = run(store)
    assert result["counts"]["R02"] == 1
    with transaction(store[0]) as db:
        assert db.run("SELECT snapshot FROM alerts").scalar() == digest(
            [(i, "触发") for i in range(1, 1301)]
        )
        assert db.run("SELECT count(*) FROM alert_events").scalar() == 1300
    upload(
        store,
        "\n".join(
            [header, *[event(i, "09:10:00") for i in range(1300, 1303)]]
        ).encode(),
    )
    assert run(store)["counts"]["R02"] == 2
    upload(
        store,
        "\n".join(
            [header, *[event(i, "09:09:59") for i in range(1303, 1306)]]
        ).encode(),
    )
    late = run(store)
    assert late["counts"]["R02"] == 1
    assert (late["scanned"], late["added"], late["superseded"]) == (3, 1, 2)
    compare_rebuild(store, late)


def test_gateway_only_then_application(store):
    upload(store, NGINX, "nginx")
    assert run(store)["scanned"] == 0
    upload(store, APP)
    delta = run(store)
    assert delta["correlations"] == {
        "matched": 3,
        "candidate": 2,
        "conflict": 1,
        "unmatched": 1,
    }
    compare_rebuild(store, delta)
