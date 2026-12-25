import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from itertools import chain, islice
from pathlib import Path
from threading import Event, Lock
from typing import LiteralString

from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import URL, create_engine, event
from sqlalchemy.exc import OperationalError

from .ledger import Ledger

PUBLICATION_WAL_PAGES = 8192


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def database(root):
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    engine = create_engine(
        URL.create("sqlite", database=str(root / "seclog.db")),
        connect_args={"timeout": 60},
    )

    ledger = Ledger(root)
    admission = Lock()
    checkpointing = Event()

    @event.listens_for(engine, "connect")
    def configure(conn, record):
        record.info["ledger"] = ledger
        record.info["admission"] = admission
        record.info["checkpointing"] = checkpointing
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
                conn.execute(f"PRAGMA wal_autocheckpoint={PUBLICATION_WAL_PAGES}")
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
    with (
        engine.connect() as conn,
        unit(conn, write, wait_for_writer=wait_for_writer) as db,
    ):
        yield db


def begin_write(conn, wait):
    # Serialize admission only. Once a request is waiting on SQLite, the worker
    # cannot race it to begin the next batch. Reads never pass through this gate.
    gate = conn.info.get("admission")
    while True:
        if gate and not gate.acquire(timeout=60):
            if wait:
                continue
            raise HTTPException(503, "数据写入繁忙，请稍后重试")
        try:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            return
        except OperationalError as exc:
            if getattr(exc.orig, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY:
                raise
            # Retry only before business statements have executed.
            if not wait:
                raise HTTPException(503, "数据写入繁忙，请稍后重试") from exc
        finally:
            if gate:
                gate.release()


@contextmanager
def unit(conn, write=False, *, wait_for_writer=False):
    with conn.begin():
        if write:
            begin_write(conn, wait_for_writer)
        else:
            conn.exec_driver_sql("BEGIN")
        db = Store(conn)
        yield db
    if db.audit_pending:
        try:
            db.ledger.sync(conn)
        finally:
            # sync reads a fresh snapshot after the business transaction commits.
            conn.rollback()


class Store:
    def __init__(self, conn):
        self.run = conn.exec_driver_sql
        self.actor = None
        self.role = None
        self.ledger = conn.info.get("ledger")
        self.audit_pending = False
        self.staged = False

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
