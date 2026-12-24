"""Use an isolated directory as a mounted share. Never configure a real destination."""

import json
import time
from threading import Event

import pytest

from app import replica
from app.access import audit
from app.db import transaction
from app.ledger import IntegrityError
from verify_archive import verify


@pytest.fixture
def share(tmp_path):
    path = tmp_path / "share"
    path.mkdir()
    (path / ".seclog-archive").touch()
    return path


def test_append_only_and_tail_check(client, share):
    engine = client.app.state.engine
    with transaction(engine) as db:
        ledger = db.ledger
    assert replica.replicate(ledger, share) == 2
    path = next(share.glob("*.jsonl"))
    stamp = path.stat().st_mtime_ns
    with transaction(engine, True) as db:
        audit(db, "test", "third")
        audit(db, "test", "fourth")
    assert replica.replicate(ledger, share) == 4
    assert replica.replicate(ledger, share) == 4
    assert path.stat().st_mtime_ns == stamp
    files = sorted(share.glob("*.jsonl"))
    assert len(files) == 2
    rows = [
        json.loads(line) for file in files for line in file.read_bytes().splitlines()
    ]
    assert [r[0] for r in rows] == [1, 2, 3, 4]
    assert not (share / "key").exists()
    checkpoint = client.get("/api/audit/integrity").json()
    assert verify(ledger, share, 2, rows[1][-1]) == {
        "count": 4,
        "head": checkpoint["head"],
    }
    with pytest.raises(IntegrityError):
        verify(ledger, share, 4, "0" * 64)
    files[-1].unlink()
    with pytest.raises(IntegrityError):
        verify(ledger, share, 4, checkpoint["head"])
    with pytest.raises(IntegrityError, match="截断"):
        replica.replicate(ledger, share)
    assert not files[-1].exists()


def test_resume_after_outage_and_offline_verification(client, share, monkeypatch):
    engine = client.app.state.engine
    with transaction(engine) as db:
        ledger = db.ledger
    monkeypatch.setattr(replica, "LIMIT", 2)
    assert replica.replicate(ledger, share) == 2
    marker = share / ".seclog-archive"
    marker.unlink()
    with transaction(engine, True) as db:
        for n in range(5):
            audit(db, "test", "while offline", str(n))
    with pytest.raises(OSError):
        replica.replicate(ledger, share)
    marker.touch()
    assert replica.replicate(ledger, share) == 7
    files = sorted(share.glob("*.jsonl"))
    assert len(files) == 4
    head = client.get("/api/audit/integrity").json()["head"]
    assert verify(ledger, share, 7, head)["count"] == 7
    files[1].write_bytes(files[1].read_bytes().replace(b"offline", b"changed"))
    with pytest.raises(IntegrityError):
        verify(ledger, share, 7, head)
    with pytest.raises(IntegrityError):
        replica.replicate(ledger, share)


def test_missing_mount_and_damaged_segment(client, share):
    with transaction(client.app.state.engine) as db:
        ledger = db.ledger
    with pytest.raises(OSError):
        replica.replicate(ledger, share.parent)
    assert replica.replicate(ledger, share) == 2
    file = next(share.glob("*.jsonl"))
    file.write_bytes(b"partial")
    with pytest.raises(IntegrityError):
        replica.replicate(ledger, share)
    assert file.read_bytes() == b"partial"


def test_manual_sync_outside_business_transaction(client, share, monkeypatch):
    url = "/api/audit/replica"
    assert not client.get(url).json()["enabled"]
    assert client.post(url).status_code == 409
    state = client.app.state
    orig = replica.replicate
    started, release = Event(), Event()

    def slow(*args):
        started.set()
        assert release.wait(8)
        return orig(*args)

    monkeypatch.setattr(replica, "replicate", slow)
    state.replica = replica.Replica(state.replica.ledger, share)
    state.replica.start()
    try:
        assert started.wait(3)
        assert client.get(url).json()["running"]
        client.post(url).raise_for_status()
        assert client.get("/api/audit").json()["items"][0]["action"] == "sync_archive"
    finally:
        release.set()
    for _ in range(100):
        status = client.get(url).json()
        if not status["running"] and status["checked"]:
            break
        time.sleep(0.02)
    assert status["count"] == status["total"] and not status["error"]
    assert str(share) not in str(status)
