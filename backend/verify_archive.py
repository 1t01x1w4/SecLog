"""Verify an offline copy against a trusted checkpoint without opening either database."""

import argparse
import json
from pathlib import Path

from app.ledger import IntegrityError, Ledger
from app.replica import verified_segments


def verify(ledger, directory, count, head):
    ledger.load_key()
    # The checkpoint requires at least one valid row.
    for record in verified_segments(ledger, directory, count, head):
        last = record
    return {"count": last[0], "head": last[-1]}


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
