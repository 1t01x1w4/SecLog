"""The report producer never waits for the response consumer."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import pytest

from app.db import transaction
from app.spool import OutputSpool, ReportSpace
from app.transfer import Transfer


def test_late_failure_reaches_reader():
    with (
        ThreadPoolExecutor(1) as pool,
        closing(OutputSpool(ReportSpace())) as file,
        closing(Transfer(file)) as transfer,
    ):

        def render():
            transfer.write(b"overview")
            raise OSError("disk full")

        stream = transfer.start(pool, render)
        assert next(stream) == b"overview"
        with pytest.raises(OSError, match="disk full"):
            next(stream)


def test_disconnect_joins_producer_before_file_cleanup():
    stopped = Event()
    with ThreadPoolExecutor(1) as pool, closing(OutputSpool(ReportSpace())) as file:
        with closing(Transfer(file)) as transfer:

            def render():
                transfer.write(b"overview")
                assert transfer.cancelled.wait(5)
                assert not file.closed
                stopped.set()

            stream = transfer.start(pool, render)
            assert next(stream) == b"overview"
        assert stopped.is_set()
    assert file.closed


def test_cancelling_during_a_query_restores_the_connection(client):
    sql = """WITH RECURSIVE numbers(n) AS (
             SELECT 1 UNION ALL SELECT n+1 FROM numbers WHERE n<10000)
             SELECT count(*) FROM numbers"""
    cancelled = Event()
    cancelled.set()
    with transaction(client.app.state.engine) as db:
        with db.interrupt_on(cancelled):
            db.run(sql).scalar()
            pytest.fail("the cancelled render kept scanning")
        assert db.run(sql).scalar() == 10000


def test_closing_wakes_a_reader_waiting_for_the_next_block():
    with ThreadPoolExecutor(2) as pool, closing(OutputSpool(ReportSpace())) as file:
        with closing(Transfer(file)) as transfer:

            def render():
                transfer.write(b"first")
                assert transfer.cancelled.wait(5)

            stream = transfer.start(pool, render)
            assert next(stream) == b"first"
            waiting = pool.submit(next, stream, None)
        assert waiting.result(timeout=2) is None


def test_slow_reader_does_not_delay_completion():
    with (
        ThreadPoolExecutor(1) as pool,
        closing(OutputSpool(ReportSpace())) as file,
        closing(Transfer(file)) as transfer,
    ):
        content = bytes(range(256)) * 2048

        def render():
            for pos in range(0, len(content), 1000):
                transfer.write(content[pos : pos + 1000])

        stream = transfer.start(pool, render)
        transfer.job.result(timeout=5)
        assert b"".join(stream) == content
