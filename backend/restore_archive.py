"""Offline audit recovery. Never overwrite an archive or change the business database."""

import argparse
import json
import os
import sqlite3
from contextlib import closing
from itertools import zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory

from app.ledger import CREATE_RECORDS, FIELDS, GENESIS, IntegrityError, Ledger
from app.replica import CREATE_HEAD, confirm, copy_segments, verified_segments
from verify_archive import verify


def primary(root, ledger):
    uri = (root / "seclog.db").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        previous = GENESIS
        for n, row in enumerate(
            db.execute(f"SELECT {FIELDS},tag FROM audit_log ORDER BY id"), 1
        ):
            copy = ledger.validate(row, n, previous)
            previous = copy[-1]
            yield copy


def reconcile(root, ledger, copies, *, dest=None):
    """Only an authenticated local suffix may extend a matching remote prefix."""
    rows = 0
    matched = 0
    with closing(primary(root, ledger)) as records, closing(copies) as copies:
        for row, copy in zip_longest(records, copies):
            if row is None:
                raise IntegrityError("归档超出主库，须先核对业务备份")
            if copy is not None:
                if row != copy:
                    raise IntegrityError(f"归档与主库不一致，记录 #{row[0]}")
                matched += 1
            elif dest is None:
                raise IntegrityError("本机归档尚未同步")
            if dest is not None:
                dest.execute("INSERT INTO records VALUES(?,?,?)", copy or row)
            rows = row[0]
    return rows, matched


def restore(root, directory, count, head, *, apply=False):
    ledger = Ledger(root)
    path = ledger.archive
    if apply and any(
        os.path.lexists(str(path) + s) for s in ("", "-journal", "-wal", "-shm")
    ):
        raise FileExistsError("已有归档或事务文件，请在独立恢复目录操作")
    ledger.load_key()
    with TemporaryDirectory(dir=ledger.folder) as tmp:
        staged = Path(tmp) / path.name
        staged.touch(mode=0o600)
        with closing(sqlite3.connect(staged)) as dest:
            dest.execute(CREATE_RECORDS)
            dest.execute(CREATE_HEAD)
            with dest:
                copies = verified_segments(ledger, directory, count, head)
                rows, matched = reconcile(root, ledger, copies, dest=dest)
                confirm(dest, matched)
            if dest.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise IntegrityError("恢复库校验失败")
        if apply:
            # Same-volume exclusive publication. Concurrent creation fails closed.
            os.link(staged, path)
    return {
        "applied": apply,
        "remote": matched,
        "from_primary": rows - matched,
        "total": rows,
    }


def reseed(root, directory, count, head, *, apply=False):
    """Recover a lost share only to a fresh marked destination."""
    marker = directory / ".seclog-archive"
    if (
        not directory.is_absolute()
        or not marker.is_file()
        or marker.is_symlink()
        or any(p != marker for p in directory.iterdir())
    ):
        raise IntegrityError("需要仅含挂载标记的新目录")
    ledger = Ledger(root)
    ledger.load_key()
    with closing(ledger.open_archive(read_only=True)) as archive:
        if (
            count < 1
            or not archive.execute(
                "SELECT 1 FROM records WHERE id=? AND tag=?", (count, head)
            ).fetchone()
        ):
            raise IntegrityError("可信校验点不匹配")
        copies = archive.execute("SELECT id,payload,tag FROM records ORDER BY id")
        rows, _ = reconcile(root, ledger, copies)
        if archive.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='replica_head'"
        ).fetchone():
            confirmed = archive.execute(
                "SELECT coalesce(max(confirmed),0) FROM replica_head"
            ).fetchone()[0]
            if rows < confirmed:
                raise IntegrityError("本机记录少于已确认的异机归档")
        if apply:
            copy_segments(ledger, archive, directory, 0, GENESIS, rows)
            if verify(ledger, directory, count, head)["count"] != rows:
                raise IntegrityError("新归档回读数量不符")
    return {"applied": apply, "total": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("restore", "reseed"))
    parser.add_argument(
        "directory",
        type=Path,
        help="Verified snapshot for restore or empty marked share for reseed",
    )
    parser.add_argument(
        "--data",
        type=Path,
        required=True,
        help="Offline data directory with trusted key and seclog.db",
    )
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--head", required=True)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Publish after validation. Default is a dry run.",
    )
    args = parser.parse_args()
    action = restore if args.mode == "restore" else reseed
    try:
        print(
            json.dumps(
                action(
                    args.data, args.directory, args.count, args.head, apply=args.apply
                )
            )
        )
    except IntegrityError as exc:
        parser.exit(1, f"归档恢复已停止，{exc}\n")
    except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
        parser.exit(1, f"归档恢复失败 ({type(exc).__name__})，请检查文件、权限和参数\n")


if __name__ == "__main__":
    main()
