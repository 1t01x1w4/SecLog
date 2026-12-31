"""Budget enforcement and early release during concurrent report consumption."""

import errno
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from types import SimpleNamespace

import pytest
from test_timeline import create_case, sample

from app import reports, spool
from app.spool import MIB, OutputSpool, ReportSpace, SpaceExhausted
from app.transfer import Transfer


def test_budget_and_output_share_the_configured_sqlite_volume(tmp_path, monkeypatch):
    monkeypatch.setenv("SQLITE_TMPDIR", str(tmp_path))
    monkeypatch.setenv("SECLOG_REPORT_TEMP_MIB", "64")
    monkeypatch.setenv("SECLOG_REPORT_RESERVE_MIB", "8")
    space = ReportSpace.from_env()
    assert space.limit == 64 * MIB and space.reserve == 8 * MIB
    assert space.directory == str(tmp_path)
    with closing(OutputSpool(space, 1)) as file:
        file.write(b"spill")
        assert space.output == spool.SEGMENT
    assert not list(tmp_path.iterdir())
    monkeypatch.setenv("SECLOG_REPORT_TEMP_MIB", "1")
    with pytest.raises(ValueError):
        ReportSpace.from_env()


def test_bound_and_reuse_across_downloads(monkeypatch):
    monkeypatch.setattr(spool, "SEGMENT", 16 * MIB)
    space = ReportSpace(32 * MIB, 0)
    with closing(OutputSpool(space, 1)) as one, closing(OutputSpool(space, 1)) as two:
        one.write(b"abc")
        two.write(b"xyz")
        assert space.output == space.used == space.limit
        with pytest.raises(SpaceExhausted), space.scratch():
            pytest.fail("overcommitted the volume")
        assert one.read(3) == b"abc"
        assert space.output == 16 * MIB
        with space.scratch():
            assert space.used == 24 * MIB
        assert two.read(1) == b"x"
        assert space.output == 16 * MIB
        assert two.read(10) == b"yz"
        assert not space.output and not space.used


def test_segments_cross_boundaries_without_retaining_read_data(monkeypatch):
    monkeypatch.setattr(spool, "SEGMENT", 256)
    space = ReportSpace()
    with closing(OutputSpool(space, 32)) as file:
        file.write(b"a" * 28)
        assert space.used == 0
        assert file.read(4) == b"aaaa"
        file.write(b"b" * 500)
        assert space.used == 512
        assert file.read(500) == b"a" * 24 + b"b" * 228
        assert space.used == 256
        assert file.read(500) == b"b" * 256
        assert space.used == 0
        file.write(b"c" * 60)
        assert file.read(500) == b"b" * 16 + b"c" * 60
    assert not space.used


def test_reservation_is_atomic(monkeypatch):
    monkeypatch.setattr(spool, "SEGMENT", 16 * MIB)
    space = ReportSpace(32 * MIB, 0)
    barrier = Barrier(3, timeout=5)

    def download():
        with closing(OutputSpool(space, 1)) as file:
            barrier.wait()
            try:
                file.write(b"payload")
                accepted = True
            except SpaceExhausted:
                accepted = False
            barrier.wait()
            return accepted

    with ThreadPoolExecutor(3) as pool:
        futures = [pool.submit(download) for _ in range(3)]
        assert sum(f.result() for f in futures) == 2
    assert space.peak == space.limit and space.used == 0


def test_late_overflow_releases_spilled_output(monkeypatch):
    space = ReportSpace(32 * MIB, 0)
    monkeypatch.setattr(spool, "SEGMENT", 32 * MIB)
    with (
        ThreadPoolExecutor(1) as pool,
        closing(OutputSpool(space, 1)) as file,
        closing(Transfer(file)) as transfer,
    ):

        def produce():
            with space.scratch():
                transfer.write(b"a")
                transfer.write(b"full")

        stream = transfer.start(pool, produce)
        assert next(stream) == b"a"
        with pytest.raises(SpaceExhausted):
            next(stream)
    assert space.used == 0


def test_sqlite_limit_and_failure_cleanup():
    space = ReportSpace(32 * MIB, 0)
    with pytest.raises(SpaceExhausted), space.scratch() as db:
        page = db.execute("PRAGMA page_size").fetchone()[0]
        assert (
            db.execute("PRAGMA max_page_count").fetchone()[0] * page
            == space.scratch_limit
        )
        db.execute("CREATE TABLE sample(payload BLOB)")
        db.execute("INSERT INTO sample VALUES(zeroblob(?))", (space.scratch_limit,))
    assert space.used == 0
    with pytest.raises(sqlite3.OperationalError), space.scratch() as db:
        db.execute("SELECT * FROM missing")
    assert space.used == 0


def test_volume_fills_after_admission(client, monkeypatch):
    create_case(client, sample(5))
    space = client.app.state.report_space
    monkeypatch.setattr(reports, "SPOOL_LIMIT", 1)

    def full(file, data):
        assert space.output == spool.SEGMENT
        raise OSError(errno.ENOSPC, "No space left")

    with monkeypatch.context() as patch:
        patch.setattr(spool.SpooledTemporaryFile, "write", full)
        assert client.get("/api/cases/1/report.zip").status_code == 507
    assert space.used == space.output == 0
    client.get("/api/cases/1/report.zip").raise_for_status()
    assert space.used == space.output == 0


def test_disk_reserve_refuses_before_sending_then_recovers(client, monkeypatch):
    create_case(client, sample(5))
    monkeypatch.setattr(reports, "EARLY_ROWS", 1)
    space = client.app.state.report_space
    with monkeypatch.context() as patch:
        patch.setattr(
            spool.shutil, "disk_usage", lambda path: SimpleNamespace(free=space.reserve)
        )
        assert client.get("/api/cases/1/report.zip").status_code == 507
        assert space.used == 0
    client.get("/api/cases/1/report.zip").raise_for_status()
    assert space.used == 0
