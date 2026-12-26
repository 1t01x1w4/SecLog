"""Isolated negative control and fault injection for the volume acceptance CLI."""

import errno
import json
import sys

import pytest

import archive_drill as drill
from app.ledger import IntegrityError


def test_isolated_negative_control():
    result = drill.run()
    assert result["status"] == "negative_control"
    assert result["recovery"]["recovered"] == result["recovery"]["reseeded"] == 2
    assert set(result["operations"]) == set(drill.OPERATIONS)


def test_never_target_a_production_archive(tmp_path):
    marker = tmp_path / ".seclog-archive"
    marker.touch()
    with pytest.raises(IntegrityError):
        drill.run(tmp_path, apply=True)
    (tmp_path / drill.MARKER).touch()
    with pytest.raises(IntegrityError):
        drill.run(tmp_path, apply=True)
    assert len(list(tmp_path.iterdir())) == 2


def test_preview_and_writable_volume_exit(tmp_path, monkeypatch, capsys):
    marker = tmp_path / drill.MARKER
    marker.touch()
    assert drill.run(tmp_path)["status"] == "preview"
    assert list(tmp_path.iterdir()) == [marker]
    monkeypatch.setattr(
        sys, "argv", ["archive_drill", "--share", str(tmp_path), "--apply"]
    )
    assert drill.main() == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "mutable"
    assert not list(tmp_path.rglob("key"))
    assert not list(tmp_path.rglob("*.db"))
    assert len(list((tmp_path / report["run"] / "segments").glob("*.jsonl"))) == 2


@pytest.mark.parametrize("error", [errno.EACCES, errno.EIO, errno.EROFS])
def test_only_explicit_access_denials_with_intact_reads_count(
    tmp_path, monkeypatch, error
):
    def denied(path, operation):
        raise OSError(error, "simulated")

    monkeypatch.setattr(drill, "attempt", denied)
    (tmp_path / drill.MARKER).touch()
    if error == errno.EACCES:
        assert drill.run(tmp_path, apply=True)["status"] == "denials_observed"
    else:
        with pytest.raises(OSError):
            drill.run(tmp_path, apply=True)


def test_interactive_drill_requires_observed_disconnect(tmp_path, monkeypatch):
    (tmp_path / drill.MARKER).touch()
    monkeypatch.setattr(drill, "pause", lambda text: None)
    with pytest.raises(IntegrityError, match="未观察到断连"):
        drill.run(tmp_path, apply=True, interactive=True)
    assert not list(tmp_path.rglob("retention"))


def test_denial_after_altering_file_is_not_success(tmp_path, monkeypatch):
    def damaged(path, operation):
        path.write_bytes(b"partial")
        raise PermissionError(errno.EACCES, "simulated")

    monkeypatch.setattr(drill, "attempt", damaged)
    with pytest.raises(IntegrityError):
        drill.retention(tmp_path, 0)
