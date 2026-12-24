"""Verify an offline copy against a trusted checkpoint without opening either database."""

import argparse
import json
from pathlib import Path

from app.ledger import GENESIS, IntegrityError, Ledger, encoded
from app.replica import segments


def verify(ledger, directory, count, head):
    if count < 1:
        raise IntegrityError("请提供至少一条记录的可信校验点")
    ledger.load_key()
    previous = GENESIS
    n = 0
    for path, first, last in segments(directory):
        with path.open("rb") as f:
            for n in range(first, last + 1):
                line = f.readline(65536)
                row = json.loads(line)
                if (
                    not isinstance(row, list)
                    or len(row) != 7
                    or encoded(row) + b"\n" != line
                ):
                    raise IntegrityError(f"记录格式异常 #{n}")
                _, _, previous = ledger.validate(row, n, previous)
                if n == count and previous != head:
                    raise IntegrityError("历史链尾与可信校验点不符")
            if f.read(1):
                raise IntegrityError("分段包含额外记录")
    if n < count:
        raise IntegrityError("归档短于可信校验点")
    return {"count": n, "head": previous}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--data",
        type=Path,
        required=True,
        help="Trusted local directory containing audit-ledger/key",
    )
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--head", required=True)
    args = parser.parse_args()
    try:
        print(
            json.dumps(verify(Ledger(args.data), args.directory, args.count, args.head))
        )
    except (OSError, ValueError, TypeError, IntegrityError) as exc:
        parser.exit(1, f"归档验证失败 ({type(exc).__name__})\n")
