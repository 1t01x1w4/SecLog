import sqlite3
from collections import deque
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime
from itertools import chain, islice
from pathlib import Path
from threading import Event, Lock
from time import perf_counter
from typing import LiteralString

from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import URL, create_engine, event
from sqlalchemy.exc import OperationalError

from .han import tokenizer
from .ledger import Ledger


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def database(root):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    engine = create_engine(
        URL.create("sqlite", database=str(root / "seclog.db")),
        connect_args={"timeout": 60},
        # Reuse connections across bursts without increasing the 15-connection cap.
        pool_size=10,
        max_overflow=5,
    )

    ledger = Ledger(root)
    admission = WriterQueue()
    checkpointing = Event()

    @event.listens_for(engine, "connect")
    def configure(conn, record):
        record.info["ledger"] = ledger
        record.info["admission"] = admission
        record.info["checkpointing"] = checkpointing
        conn.create_function("han_terms", 2, tokenizer(), deterministic=True)
        conn.execute("PRAGMA foreign_keys=ON")
        # Keep more index pages hot during large imports without relaxing durability.
        conn.execute("PRAGMA cache_size=-8192")
        conn.execute("PRAGMA temp_store=FILE")

    @event.listens_for(engine, "checkout")
    def pace(conn, record, proxy):
        # Keep ordinary short requests from doing the worker's checkpoint.
        # A pooled connection returns to its original policy on the next checkout.
        if checkpointing.is_set():
            if "checkpoint_pages" not in record.info:
                record.info["checkpoint_pages"] = conn.execute(
                    "PRAGMA wal_autocheckpoint"
                ).fetchone()[0]
                # The detached worker owns checkpoints during this interval.
                conn.execute("PRAGMA wal_autocheckpoint=0")
        elif "checkpoint_pages" in record.info:
            pages = record.info.pop("checkpoint_pages")
            conn.execute(f"PRAGMA wal_autocheckpoint={pages}")

    config = Config()
    config.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[1] / "migrations")
    )
    with engine.begin() as conn:
        conn.exec_driver_sql("PRAGMA journal_mode=WAL")
        # SQLite's legacy transaction mode does not start a transaction for DDL.
        # Keep index replacement, backfill and Alembic's revision update atomic.
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        config.attributes["connection"] = conn
        upgrade = "tag" not in {
            row[1] for row in conn.exec_driver_sql("PRAGMA table_info(audit_log)")
        }
        command.upgrade(config, "head")
        ledger.initialize(conn, upgrade)
    return engine


@contextmanager
def transaction(engine, write=False, *, wait_for_writer=False):
    with engine.connect() as conn:
        gate = conn.info.get("admission") if write and not wait_for_writer else None
        activity = gate.foreground() if gate else nullcontext()
        with activity, unit(conn, write, wait_for_writer=wait_for_writer) as db:
            yield db


SLOW_WRITE = 0.150


class Ticket:
    def __init__(self):
        self.ready = Event()
        self.done = Event()
        self.arrived = perf_counter()


class WriterQueue:
    """One FIFO per engine. Handoff after commit or rollback, before archive I/O."""

    def __init__(self):
        self.lock = Lock()
        self.queue = deque()
        self.idle = Event()
        self.idle.set()
        self.active_requests = 0
        self.slow_until = 0.0
        self.resume_at = 0.0
        self.quiet = Event()
        self.quiet.set()

    @contextmanager
    def foreground(self):
        # A request still needs disk time after releasing its FIFO ticket.
        # Only background work waits for this signal, never another request.
        start = perf_counter()
        with self.lock:
            self.active_requests += 1
            self.quiet.clear()
        try:
            yield
        finally:
            with self.lock:
                end = perf_counter()
                if end - start >= SLOW_WRITE:
                    self.slow_until = end + 1.0
                if end - start >= 0.500:
                    # Use one shared deadline for a burst of slow commits.
                    self.resume_at = end + 0.200
                self.active_requests -= 1
                if not self.active_requests:
                    self.quiet.set()

    def under_pressure(self):
        # Only pace the publisher when requests are still arriving. A past
        # spike must not penalize a subsequent quiet period.
        with self.lock:
            now = perf_counter()
            stalled = bool(self.queue) and now - self.queue[0].arrived >= SLOW_WRITE
            return self.active_requests > 0 and (stalled or now < self.slow_until)

    def publisher_delay(self):
        # A disk stall can outlive the current foreground queue. Sample once
        # per batch so sustained pressure cannot starve the publisher.
        with self.lock:
            return max(0.0, self.resume_at - perf_counter())

    def drain_burst(self, timeout=0.050):
        # Wait only for the writers already in line. New arrivals cannot
        # extend this fence, even when the queue never becomes empty.
        with self.lock:
            tail = self.queue[-1].done if self.queue else None
        if tail:
            tail.wait(timeout)

    @contextmanager
    def turn(self, timeout=60):
        ticket = Ticket()
        with self.lock:
            self.idle.clear()
            self.queue.append(ticket)
            if len(self.queue) == 1:
                ticket.ready.set()
        try:
            if not ticket.ready.wait(timeout):
                raise HTTPException(503, "数据写入繁忙，请稍后重试")
            yield
        finally:
            with self.lock:
                self.queue.remove(ticket)
                ticket.done.set()
                if self.queue:
                    self.queue[0].ready.set()
                else:
                    self.idle.set()


def begin_write(conn, wait):
    while True:
        try:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            return
        except OperationalError as exc:
            if getattr(exc.orig, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY:
                raise
            # External SQLite writers do not pass through the in-process queue.
            if not wait:
                raise HTTPException(503, "数据写入繁忙，请稍后重试") from exc


@contextmanager
def unit(conn, write=False, *, wait_for_writer=False):
    gate = conn.info.get("admission") if write else None
    turn = gate.turn(None if wait_for_writer else 60) if gate else nullcontext()
    queued = perf_counter()
    with turn:
        admitted = perf_counter()
        with conn.begin():
            if write:
                begin_write(conn, wait_for_writer)
            else:
                conn.exec_driver_sql("BEGIN")
            db = Store(conn)
            yield db
            if db.audit_pending:
                committing = perf_counter()
        if db.audit_pending:
            db.committed_at = perf_counter()
            db.queue_seconds = admitted - queued
            db.commit_seconds = db.committed_at - committing
    if db.audit_pending:
        try:
            # Let a short burst share one durable archive commit. Never wait
            # indefinitely for a quiet queue or block the next main writer.
            if gate:
                gate.drain_burst()
            db.ledger.sync(conn, db.audit_pending)
        finally:
            # sync reads a fresh snapshot after the business transaction commits.
            conn.rollback()


class Store:
    def __init__(self, conn):
        self.run = conn.exec_driver_sql
        self._conn = conn
        self.actor = None
        self.role = None
        self.ledger = conn.info.get("ledger")
        self.audit_pending = 0
        self.committed_at = None
        self.queue_seconds = self.commit_seconds = 0.0
        self.staged = False
        self._gate = conn.info.get("admission")

    @contextmanager
    def interrupt_on(self, cancelled):
        # Only the owner of this checked-out connection installs the callback.
        driver = self._conn.connection.driver_connection
        driver.set_progress_handler(cancelled.is_set, 10_000)
        try:
            yield
        except OperationalError as exc:
            if (
                not cancelled.is_set()
                or getattr(exc.orig, "sqlite_errorcode", None)
                != sqlite3.SQLITE_INTERRUPT
            ):
                raise
        finally:
            driver.set_progress_handler(None, 0)

    def yield_to_writers(self):
        # Only TEMP-table computation may yield, never a main write transaction.
        if self.staged and self._gate and not self._gate.idle.is_set():
            self._gate.idle.wait(timeout=0.012)

    def rows(self, sql, *args):
        return [dict(r) for r in self.run(sql, args).mappings()]

    def one(self, sql, *args):
        row = self.run(sql, args).mappings().first()
        if row is None:
            raise HTTPException(404, "记录不存在")
        return dict(row)

    def insert_many(
        self,
        table: LiteralString,
        columns: LiteralString,
        rows,
        *,
        conflict: LiteralString = "",
    ):
        """Identifiers are fixed by callers. Bind all values, at most 999 per statement."""
        width = columns.count(",") + 1
        group = "(" + ",".join("?" for _ in range(width)) + ")"
        iterator = iter(rows)
        while batch := list(islice(iterator, 999 // width)):
            values = ",".join([group] * len(batch))
            self.run(
                f"INSERT INTO {table}({columns}) VALUES {values} {conflict}",
                tuple(chain.from_iterable(batch)),
            )

    def insert(self, sql, *args):
        return self.run(sql, args).lastrowid
