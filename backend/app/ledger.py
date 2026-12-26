"""Authenticated audit chain plus a separately committed, recoverable archive."""

import hmac
import json
import logging
import os
import secrets
import sqlite3
from contextlib import closing
from itertools import zip_longest
from threading import Lock

from fastapi import HTTPException

FIELDS = "id,recorded,actor,action,target,status"
CREATE_RECORDS = "CREATE TABLE records(id INTEGER PRIMARY KEY,payload BLOB NOT NULL,tag TEXT NOT NULL)"
GENESIS = "0" * 64


class IntegrityError(RuntimeError):
    pass


def encoded(values):
    return json.dumps(list(values), ensure_ascii=False, separators=(",", ":")).encode()


class Ledger:
    def __init__(self, root):
        self.folder = root / "audit-ledger"
        self.archive = self.folder / "archive.db"
        self.secret = self.folder / "key"
        self._sync_lock = Lock()
        self._synced = 0

    def load_key(self):
        self.key = self.secret.read_bytes()
        if len(self.key) != 32:
            raise IntegrityError("审计密钥无效")

    def tag(self, previous, values):
        return hmac.digest(
            self.key, previous.encode("ascii") + encoded(values), "sha256"
        ).hex()

    def open_archive(self, *, read_only=False):
        if not hmac.compare_digest(self.key, self.secret.read_bytes()):
            raise IntegrityError("审计密钥已变更")
        mode = "ro" if read_only else "rw"
        return sqlite3.connect(
            self.archive.resolve().as_uri() + "?mode=" + mode, uri=True, timeout=60
        )

    def initialize(self, conn, upgrade):
        if upgrade:
            self.folder.mkdir(mode=0o700, exist_ok=True)
            if not self.secret.exists() and not self.archive.exists():
                with os.fdopen(
                    os.open(
                        self.secret,
                        os.O_CREAT
                        | os.O_EXCL
                        | os.O_WRONLY
                        | getattr(os, "O_BINARY", 0),
                        0o600,
                    ),
                    "wb",
                ) as out:
                    out.write(secrets.token_bytes(32))
                    out.flush()
                    os.fsync(out.fileno())
            if not self.archive.exists():
                with closing(sqlite3.connect(self.archive)) as archive:
                    archive.execute(CREATE_RECORDS)
        self.load_key()
        if upgrade:
            previous = GENESIS
            for row in conn.exec_driver_sql(
                f"SELECT {FIELDS} FROM audit_log ORDER BY id"
            ):
                previous = self.tag(previous, row)
                conn.exec_driver_sql(
                    "UPDATE audit_log SET tag=? WHERE id=?", (previous, row[0])
                )
        self.check(conn, recover=True)

    def append(self, db, values):
        last = db.run("SELECT id,tag FROM audit_log ORDER BY id DESC LIMIT 1").first()
        num, previous = last or (0, GENESIS)
        if not db.audit_pending:
            try:
                with closing(self.open_archive()) as archive:
                    self.anchor(db.run, archive)
            except (IntegrityError, sqlite3.Error, OSError) as exc:
                raise HTTPException(503, "审计归档异常，已中止写入") from exc
        row = (num + 1, *values)
        db.run(
            f"INSERT INTO audit_log({FIELDS},tag) VALUES(?,?,?,?,?,?,?)",
            (*row, self.tag(previous, row)),
        )
        db.audit_pending = row[0]

    def anchor(self, run, archive):
        end = archive.execute(
            "SELECT id,payload,tag FROM records ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if not end:
            return 0, GENESIS
        n = end[0]
        row = run(f"SELECT {FIELDS},tag FROM audit_log WHERE id=?", (n,)).first()
        previous = (
            GENESIS
            if n == 1
            else run("SELECT tag FROM audit_log WHERE id=?", (n - 1,)).scalar()
        )
        if not row or not previous or self.validate(row, n, previous) != end:
            raise IntegrityError("审计归档与数据库末端不一致")
        return n, end[-1]

    def validate(self, row, n, previous):
        if row[0] != n or row[-1] != self.tag(previous, row[:-1]):
            raise IntegrityError(f"审计链异常，记录 #{n}")
        return (n, encoded(row[:-1]), row[-1])

    def check(self, conn, *, recover=False):
        """Stream both histories. Recovery only copies a valid committed suffix."""
        with closing(self.open_archive()) as archive, archive:
            archive.execute("BEGIN IMMEDIATE")
            if not conn.in_transaction():
                conn.exec_driver_sql("BEGIN")
            rows = conn.exec_driver_sql(
                f"SELECT {FIELDS},tag FROM audit_log ORDER BY id"
            )
            copies = archive.execute("SELECT id,payload,tag FROM records ORDER BY id")
            count, previous = 0, GENESIS
            for row, copy in zip_longest(rows, copies):
                count += 1
                if row is None:
                    raise IntegrityError(f"审计记录缺失，记录 #{count}")
                expected = self.validate(row, count, previous)
                if copy is None and recover:
                    archive.execute("INSERT INTO records VALUES(?,?,?)", expected)
                elif copy is None:
                    raise IntegrityError(f"归档尚未同步，记录 #{count}，请稍后复查")
                elif expected != copy:
                    raise IntegrityError(f"审计归档不一致，记录 #{count}")
                previous = row[-1]
            return {"valid": True, "count": count, "head": previous}

    def sync(self, conn, through):
        # A concurrent flush may already have included this commit. Advance
        # the watermark only after the archive transaction committed successfully.
        with self._sync_lock:
            if through > self._synced:
                self._flush(conn)

    def _flush(self, conn):
        try:
            with closing(self.open_archive()) as archive, archive:
                archive.execute("BEGIN IMMEDIATE")
                conn.exec_driver_sql("BEGIN")
                n, previous = self.anchor(conn.exec_driver_sql, archive)
                for row in conn.exec_driver_sql(
                    f"SELECT {FIELDS},tag FROM audit_log WHERE id>? ORDER BY id", (n,)
                ):
                    n += 1
                    archive.execute(
                        "INSERT INTO records VALUES(?,?,?)",
                        self.validate(row, n, previous),
                    )
                    previous = row[-1]
            self._synced = n
        except Exception:
            # Business data is already committed. Startup verifies and catches up.
            logging.getLogger(__name__).exception("审计归档未同步，请立即校验")
