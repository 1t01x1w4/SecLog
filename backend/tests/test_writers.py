"""Writer admission, rollback, and post-commit archive synchronization."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from time import monotonic, sleep

import pytest
from fastapi import HTTPException
from test_controls import setup_case

from app.access import audit
from app.db import WriterQueue, transaction


def test_pressure_pacing_needs_an_active_request_and_expires(monkeypatch):
    gate = WriterQueue()
    clock = [1.0]
    monkeypatch.setattr("app.db.perf_counter", lambda: clock[0])
    with gate.foreground():
        assert not gate.under_pressure()
        clock[0] += 0.3
    assert not gate.under_pressure()
    with gate.foreground():
        assert gate.under_pressure()
        clock[0] += 2
        assert not gate.under_pressure()


def test_pacing_detects_a_stalled_turn_before_first_completion(monkeypatch):
    gate = WriterQueue()
    clock = [1.0]
    monkeypatch.setattr("app.db.perf_counter", lambda: clock[0])
    with gate.foreground(), gate.turn():
        assert not gate.under_pressure()
        clock[0] += 0.2
        assert gate.under_pressure()
    assert not gate.under_pressure()


def test_stalled_burst_shares_a_bounded_publisher_delay(monkeypatch):
    gate = WriterQueue()
    clock = [1.0]
    monkeypatch.setattr("app.db.perf_counter", lambda: clock[0])
    with gate.foreground(), gate.foreground():
        clock[0] += 0.55
    assert gate.quiet.is_set()
    assert gate.publisher_delay() == pytest.approx(0.2)
    clock[0] += 0.1
    assert gate.publisher_delay() == pytest.approx(0.1)
    clock[0] += 1
    assert gate.publisher_delay() == 0


def test_timeout_removes_only_the_waiting_ticket():
    gate = WriterQueue()
    with gate.turn():
        with pytest.raises(HTTPException) as error, gate.turn(0):
            pytest.fail("overlapping writer")
        assert error.value.status_code == 503
        assert len(gate.queue) == 1
    with gate.turn(0):
        assert len(gate.queue) == 1


def test_burst_fence_does_not_wait_for_later_arrivals():
    gate = WriterQueue()
    waiting, held, release = Event(), Event(), Event()

    def later():
        with gate.turn():
            held.set()
            assert release.wait(5)

    with ThreadPoolExecutor(2) as pool:
        with gate.turn():
            done = gate.queue[-1].done
            wait = done.wait

            def observed(timeout):
                waiting.set()
                return wait(timeout)

            done.wait = observed
            fence = pool.submit(gate.drain_burst, 5)
            assert waiting.wait(2)
            arrival = pool.submit(later)
            end = monotonic() + 3
            while len(gate.queue) < 2:
                assert monotonic() < end
                sleep(0.005)
        try:
            assert held.wait(2)
            fence.result(timeout=1)
        finally:
            release.set()
        arrival.result()
    assert gate.idle.is_set()


def test_writer_rollback_preserves_fifo_and_readers(client):
    engine = client.app.state.engine
    order = []

    def run(i):
        with transaction(engine, True) as db:
            order.append(i)
            audit(db, "test", str(i))
            if i == 1:
                raise RuntimeError("cancel")

    with ThreadPoolExecutor(max_workers=4) as pool:
        with engine.connect() as conn:
            gate = conn.info["admission"]
        with transaction(engine, True):
            futures = []
            for i in range(4):
                futures.append(pool.submit(run, i))
                end = monotonic() + 5
                while len(gate.queue) < i + 2:
                    assert monotonic() < end
                    sleep(0.005)
            with transaction(engine) as reader:
                assert reader.run("SELECT count(*) FROM audit_log").scalar() == 2
            assert not order
        for i, f in enumerate(futures):
            if i == 1:
                with pytest.raises(RuntimeError, match="cancel"):
                    f.result(timeout=5)
            else:
                f.result(timeout=5)
    assert order == list(range(4))
    assert client.get("/api/audit/integrity").json()["count"] == 5


def test_slow_archive_does_not_hold_writer_turn(client, monkeypatch):
    engine = client.app.state.engine
    with transaction(engine) as db:
        ledger = db.ledger
    entered, release, second = Event(), Event(), Event()
    original = ledger._flush

    def paused(conn):
        entered.set()
        assert release.wait(5)
        original(conn)

    def write(i):
        with transaction(engine, True) as db:
            audit(db, "test", str(i))
            if i == 2:
                second.set()

    monkeypatch.setattr(ledger, "_flush", paused)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(write, 1)
        try:
            assert entered.wait(3)
            other = pool.submit(write, 2)
            assert second.wait(3)
            with engine.connect() as conn:
                gate = conn.info["admission"]
                assert not gate.quiet.is_set()
        finally:
            release.set()
        first.result()
        other.result()
    assert gate.quiet.is_set() and gate.active_requests == 0
    assert client.get("/api/audit/integrity").json()["count"] == 4


def test_failed_sync_never_acknowledges_an_uncommitted_copy(client, monkeypatch):
    engine = client.app.state.engine
    with transaction(engine) as db:
        ledger = db.ledger
    prior = ledger._synced
    original = ledger.open_archive
    calls = 0

    def interrupt_flush():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("transient archive failure")
        return original()

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "open_archive", interrupt_flush)
        with transaction(engine, True) as db:
            audit(db, "test", "committed")
    assert ledger._synced == prior
    with transaction(engine, True) as db:
        audit(db, "test", "retry")
    assert ledger._synced == prior + 2
    assert client.get("/api/audit/integrity").json()["count"] == prior + 2


def test_http_burst_exceeds_connection_pool(client):
    setup_case(client)
    barrier = Barrier(24)

    def add(i):
        barrier.wait(timeout=15)
        response = client.post(
            "/api/cases/1/entries",
            json={
                "author": "test",
                "kind": "笔记",
                "content": f"concurrent-{i}",
            },
        )
        response.raise_for_status()

    with ThreadPoolExecutor(max_workers=24) as pool:
        list(pool.map(add, range(24)))
    rows = client.get("/api/cases/1/history/entries").json()["items"]
    assert {r["content"] for r in rows if r["kind"] == "笔记"} == {
        f"concurrent-{i}" for i in range(24)
    }
    assert client.get("/api/audit/integrity").json()["valid"]


def test_bursts_keep_exactly_one_audit_per_commit(client):
    engine = client.app.state.engine
    start = Barrier(8)

    def write(worker):
        for i in range(5):
            start.wait(timeout=10)
            with transaction(engine, True) as db:
                audit(db, "burst", "write", f"{worker}-{i}")

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write, range(8)))
    with transaction(engine) as db:
        assert (
            db.run(
                "SELECT count(distinct target) FROM audit_log WHERE actor='burst'"
            ).scalar()
            == 40
        )
    assert client.get("/api/audit/integrity").json()["count"] == 42
