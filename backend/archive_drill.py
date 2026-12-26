"""Exercise recovery and retention with disposable synthetic records only."""

import argparse
import errno
import json
import os
import secrets
import shutil
import sqlite3
import stat
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from app.access import audit
from app.db import database, now, transaction
from app.ledger import IntegrityError, Ledger
from app.replica import compare, replicate
from restore_archive import reseed, restore
from verify_archive import verify

MARKER = ".seclog-drill"
OPERATIONS = ("overwrite", "append", "truncate", "rename", "delete")


def check_target(target):
    marker = target / MARKER
    if (
        not target.is_absolute()
        or target.is_symlink()
        or getattr(target.lstat(), "st_file_attributes", 0)
        & stat.FILE_ATTRIBUTE_REPARSE_POINT
        or not marker.is_file()
        or marker.is_symlink()
        or marker.stat().st_size
        or any(path != marker for path in target.iterdir())
    ):
        raise IntegrityError("需要仅含空 .seclog-drill 标记的专用验收目录")


def exclusive(path, data):
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    compare(path, data)


def marked(folder, volume):
    folder.mkdir(mode=0o700)
    exclusive(folder / ".seclog-archive", volume.encode())
    return folder


def pause(text):
    print(text, file=sys.stderr, flush=True)
    input()


def outage(ledger, share, volume, interactive):
    # Never disconnect anything automatically. Without an operator, present
    # a missing mount path to the exact same replication routine.
    if interactive:
        pause("请断开专用验收卷，确认服务账号已无法访问后按回车。")
    unavailable = share if interactive else share / "missing-mount"
    try:
        replicate(ledger, unavailable, volume)
    except OSError:
        if interactive:
            pause("已观察到不可用。请恢复原挂载后按回车。")
        return
    raise IntegrityError("未观察到断连，停止演练")


def recovery(root, folder, interactive):
    volume = secrets.token_hex(12)
    share = marked(folder / "segments", volume)
    live = root / "source"
    engine = database(live)
    try:
        with transaction(engine, True) as db:
            audit(db, "drill", "baseline")
            ledger = db.ledger
        if replicate(ledger, share, volume) != 1:
            raise IntegrityError("初次同步失败")
        with transaction(engine, True) as db:
            audit(db, "drill", "pending")
        outage(ledger, share, volume, interactive)
        with engine.connect() as conn:
            checkpoint = ledger.check(conn)
        count, head = checkpoint["count"], checkpoint["head"]
        if replicate(ledger, share, volume) != count:
            raise IntegrityError("恢复同步失败")
    finally:
        engine.dispose()
    cold = root / "new-local"
    (cold / "audit-ledger").mkdir(parents=True, mode=0o700)
    for name in ("seclog.db", "audit-ledger/key"):
        shutil.copyfile(live / name, cold / name)
    restored = restore(cold, share, count, head, apply=True)
    if restored["remote"] != count or restored["from_primary"]:
        raise IntegrityError("异机恢复记录数不符")
    replacement = marked(folder / "replacement", secrets.token_hex(12))
    reseed(cold, replacement, count, head, apply=True)
    if verify(Ledger(cold), replacement, count, head) != {"count": count, "head": head}:
        raise IntegrityError("重建卷验证失败")
    return {
        "outage": "operator" if interactive else "simulated",
        "recovered": count,
        "reseeded": count,
        "head": head,
    }


def attempt(path, operation):
    if operation == "delete":
        path.unlink()
    elif operation == "rename":
        path.rename(path.with_name(secrets.token_hex(16) + ".jsonl"))
    else:
        flags = os.O_WRONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        if operation == "append":
            flags |= os.O_APPEND
        fd = os.open(path, flags)
        try:
            if operation == "truncate":
                os.ftruncate(fd, 0)
            elif os.write(fd, b"!") != 1:
                raise OSError("short probe write")
            os.fsync(fd)
        finally:
            os.close(fd)


def retention(folder, settle):
    # Exclusively created files, one per operation. Never target audit segments.
    probes = folder / "retention"
    probes.mkdir(mode=0o700)
    payload = json.dumps({"synthetic": secrets.token_hex(24)}).encode() + b"\n"
    targets = {}
    for n, operation in enumerate(OPERATIONS, 1):
        path = probes / f"{n:020}-{n:020}.jsonl"
        exclusive(path, payload)
        targets[operation] = path
    time.sleep(settle)
    results = {}
    for operation, path in targets.items():
        compare(path, payload)
        try:
            attempt(path, operation)
        except OSError as exc:
            # A lost connection, sharing violation or read-only mount is
            # inconclusive. Require explicit denial AND intact readback.
            if exc.errno not in (errno.EACCES, errno.EPERM) or getattr(
                exc, "winerror", None
            ) not in (None, 5):
                raise
            compare(path, payload)
            results[operation] = "denied"
        else:
            results[operation] = "allowed"
    exclusive(probes / f"{6:020}-{6:020}.jsonl", payload)
    return results


def run(target=None, *, apply=False, settle=0, interactive=False):
    report = {
        "mode": "isolated" if target is None else "volume",
        "started": now(),
        "settle_seconds": settle,
    }
    if target is not None:
        check_target(target)
        if not apply:
            return dict(report, status="preview")
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        folder = (target or root) / ("drill-" + secrets.token_hex(12))
        folder.mkdir(mode=0o700)
        report["run"] = folder.name
        report["recovery"] = recovery(root, folder, interactive)
        results = retention(folder, settle)
        report["operations"] = results
        if target is None:
            ok = all(value == "allowed" for value in results.values())
            status = "negative_control" if ok else "unexpected_control"
        else:
            ok = all(value == "denied" for value in results.values())
            status = "denials_observed" if ok else "mutable"
        return dict(report, status=status, finished=now())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--share", type=Path, help="Dedicated test volume, never a production archive"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write and try mutations only on new drill files",
    )
    parser.add_argument(
        "--settle-seconds",
        type=int,
        default=0,
        help="Allow time for storage-side sealing",
    )
    parser.add_argument(
        "--interactive-outage",
        action="store_true",
        help="Wait for operator disconnect and reconnect",
    )
    args = parser.parse_args()
    if args.settle_seconds < 0 or args.settle_seconds > 86400:
        parser.error("settle time must be between 0 and 86400 seconds")
    if args.interactive_outage and not (args.share and args.apply):
        parser.error("--interactive-outage requires --share and --apply")
    if args.apply and not args.share:
        parser.error("--apply requires --share")
    try:
        report = run(
            args.share,
            apply=args.apply,
            settle=args.settle_seconds,
            interactive=args.interactive_outage,
        )
    except (
        IntegrityError,
        OSError,
        sqlite3.Error,
        EOFError,
        ValueError,
        TypeError,
    ) as exc:
        print(
            json.dumps(
                {
                    "status": "inconclusive",
                    "error": type(exc).__name__,
                    "errno": getattr(exc, "errno", None),
                }
            )
        )
        return 1
    print(json.dumps(report))
    return (
        0
        if report["status"] in ("preview", "denials_observed", "negative_control")
        else 2
    )


if __name__ == "__main__":
    sys.exit(main())
