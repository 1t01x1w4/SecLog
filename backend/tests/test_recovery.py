"""End-to-end recovery drills against disposable, stopped database copies."""

import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from app.access import audit
from app.db import database, transaction
from app.ledger import IntegrityError, Ledger
from app.main import ROOT
from app.replica import replicate
from restore_archive import reseed, restore
from verify_archive import verify


def marked(path):
    path.mkdir()
    (path / ".seclog-archive").touch()
    return path


@pytest.fixture
def cold_copy(tmp_path):
    live = tmp_path / "source"
    share = marked(tmp_path / "share")
    engine = database(live)
    try:
        with transaction(engine, True) as db:
            audit(db, "owner", "start")
            audit(db, "owner", "seal")
        with transaction(engine) as db:
            checkpoint = tuple(db.run("SELECT id,tag FROM audit_log WHERE id=2").one())
            assert replicate(db.ledger, share) == 2
        with transaction(engine, True) as db:
            audit(db, "owner", "after checkpoint")
    finally:
        engine.dispose()
    recovered = tmp_path / "recovered"
    (recovered / "audit-ledger").mkdir(parents=True)
    for rel in ("audit-ledger/key", "seclog.db"):
        shutil.copyfile(live / rel, recovered / rel)
    return recovered, share, checkpoint


def test_dry_run_install_restart_and_reseed(cold_copy, tmp_path):
    root, share, checkpoint = cold_copy
    ledger = Ledger(root)
    before = (root / "seclog.db").read_bytes()
    assert restore(root, share, *checkpoint) == {
        "applied": False,
        "remote": 2,
        "from_primary": 1,
        "total": 3,
    }
    assert not ledger.archive.exists()
    assert restore(root, share, *checkpoint, apply=True)["applied"]
    assert (root / "seclog.db").read_bytes() == before
    with pytest.raises(FileExistsError):
        restore(root, share, *checkpoint, apply=True)
    engine = database(root)
    try:
        with engine.connect() as conn:
            restored = conn.info["ledger"]
            assert restored.check(conn)["count"] == 3
            with closing(restored.open_archive()) as db:
                assert db.execute("SELECT confirmed FROM replica_head").fetchone() == (
                    2,
                )
        assert replicate(restored, share) == 3
        with transaction(engine, True) as db:
            audit(db, "owner", "after recovery")
    finally:
        engine.dispose()
    new = marked(tmp_path / "new")
    with pytest.raises(IntegrityError):
        reseed(root, new, 2, "0" * 64, apply=True)
    assert reseed(root, new, *checkpoint) == {"applied": False, "total": 4}
    assert not list(new.glob("*.jsonl"))
    assert reseed(root, new, *checkpoint, apply=True) == {"applied": True, "total": 4}
    assert verify(ledger, new, *checkpoint)["count"] == 4
    with pytest.raises(IntegrityError):
        reseed(root, new, *checkpoint, apply=True)


def test_restore_cli_defaults_to_preview(cold_copy):
    root, share, (count, head) = cold_copy
    command = [
        sys.executable,
        str(ROOT / "backend/restore_archive.py"),
        "restore",
        str(share),
        "--data",
        str(root),
        "--count",
        str(count),
        "--head",
        head,
    ]
    preview = subprocess.run(command, capture_output=True, check=True)
    assert not json.loads(preview.stdout)["applied"]
    assert not Ledger(root).archive.exists()
    installed = subprocess.run([*command, "--apply"], capture_output=True, check=True)
    assert json.loads(installed.stdout)["total"] == 3
    assert Ledger(root).archive.is_file()


@pytest.mark.parametrize(
    "damage", ["short", "head", "primary", "fork", "ahead", "incomplete", "sidecar"]
)
def test_recovery_never_publishes_conflicts(cold_copy, damage):
    root, share, checkpoint = cold_copy
    ledger = Ledger(root)
    ledger.load_key()
    if damage == "short":
        checkpoint = (3, "0" * 64)
    elif damage == "head":
        checkpoint = (2, "0" * 64)
    elif damage == "incomplete":
        with next(share.glob("*.jsonl")).open("ab") as f:
            f.write(b"x")
    elif damage == "sidecar":
        (ledger.folder / "archive.db-wal").touch()
    else:
        with closing(sqlite3.connect(root / "seclog.db")) as db, db:
            if damage == "ahead":
                db.execute("DROP TRIGGER audit_no_delete")
                db.execute("DELETE FROM audit_log WHERE id>=2")
            else:
                db.execute("DROP TRIGGER audit_immutable")
                db.execute("UPDATE audit_log SET action='different' WHERE id=2")
                if damage == "fork":
                    row = db.execute("SELECT * FROM audit_log WHERE id=2").fetchone()
                    previous = db.execute(
                        "SELECT tag FROM audit_log WHERE id=1"
                    ).fetchone()[0]
                    db.execute(
                        "UPDATE audit_log SET tag=? WHERE id=2",
                        (ledger.tag(previous, row[:-1]),),
                    )
    with pytest.raises((IntegrityError, FileExistsError)):
        restore(root, share, *checkpoint, apply=True)
    assert not ledger.archive.exists()
    assert not [x for x in ledger.folder.iterdir() if x.is_dir()]
