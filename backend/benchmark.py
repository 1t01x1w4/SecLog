"""固定种子，每次在新进程和临时库中测量。生成数据和核对结果不计时。"""

import argparse
import hashlib
import json
import platform
import random
import statistics
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import psutil

from app.batches import analyze, import_file
from app.db import database, transaction
from app.ingest import HEADER


def audit_sample(root, n):
    rng = random.Random(42)
    data = root / "data.csv"
    with data.open("w", encoding="utf8") as f:
        print(",".join(HEADER), file=f)
        for i in range(n):
            if i % 100 == 99:
                print("invalid", file=f)
                continue
            if i % 100 != 98:
                line = f"{i},2026-11-01 10:{i // 60 % 60:02}:{i % 60:02},U-{rng.randrange(5000)},DOWNLOAD,SUCCESS,V-{rng.randrange(100)},192.0.2.10,,"
            print(line, file=f)
    return {"audit": data}


def mixed_sample(root, n, offset=0):
    """每组 3 个应用请求、3 个网关响应、2 次 SSH 和 2 次 Windows 登录。"""
    if n % 10:
        raise ValueError("四源基准条数须为 10 的倍数")
    paths = {k: root / k for k in ("audit", "nginx", "linux", "windows")}
    start = datetime(2026, 11, 1, 10)
    with (
        paths["audit"].open("w") as audit,
        paths["nginx"].open("w") as nginx,
        paths["linux"].open("w") as linux,
        paths["windows"].open("w") as windows,
    ):
        print(",".join(HEADER) + ",request_id", file=audit)
        print("<Events>", file=windows)
        for i in range(offset // 10, (offset + n) // 10):
            ip = f"192.0.2.{i % 50 + 1}"
            stamp = (start + timedelta(seconds=i)).isoformat()
            for j in range(3):
                idx = i * 3 + j
                print(
                    f"{idx},{stamp},U-{i},DOWNLOAD,SUCCESS,V-{j},{ip},,,r{idx}",
                    file=audit,
                )
                print(
                    json.dumps(
                        {
                            "time_iso8601": stamp + "Z",
                            "remote_addr": ip,
                            "request_method": "GET",
                            "uri": f"/api/videos/V-{j}/download",
                            "request_id": f"r{idx}",
                            "status": 200,
                            "body_bytes_sent": 800,
                        }
                    ),
                    file=nginx,
                )
            for j in range(2):
                idx = i * 2 + j + 1
                print(
                    f"{stamp}Z bastion sshd[{idx}]: Accepted publickey for user from {ip} port 51000 ssh2",
                    file=linux,
                )
                print(
                    f'<Event><System><Provider Name="Microsoft-Windows-Security-Auditing"/><Channel>Security</Channel><EventID>4624</EventID><TimeCreated SystemTime="{stamp}Z"/><Computer>node</Computer><EventRecordID>{idx}</EventRecordID></System><EventData><Data Name="TargetUserName">user</Data><Data Name="LogonType">3</Data><Data Name="IpAddress">{ip}</Data></EventData></Event>',
                    file=windows,
                )
        print("</Events>", file=windows)
    return paths


def peak_memory():
    if sys.platform == "win32":
        return psutil.Process().memory_info().peak_wset / 2**20
    import resource

    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (
        2**20 if sys.platform == "darwin" else 1024
    )


def sample(n, scenario):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        files = (mixed_sample if scenario == "mixed" else audit_sample)(root, n)
        engine = database(root)
        try:
            stats = []
            start = perf_counter()
            for kind, path in files.items():
                with path.open("rb") as stream:
                    stats.append(
                        import_file(
                            engine, root, stream, "bench", "UTC", kind, large=n > 200000
                        )
                    )
            imported = perf_counter()
            with transaction(engine, True) as db:
                result = analyze(db, "bench")
            analyzed = perf_counter()
            peak = peak_memory()
            with transaction(engine, True) as db:
                again = analyze(db, "bench")
            repeated = perf_counter()
            assert again["added"] == again["superseded"] == 0
            assert result["counts"] == again["counts"]
            with transaction(engine, False) as db:
                checksum = hashlib.sha256()
                for fingerprint, snapshot in db.run(
                    "SELECT fingerprint,snapshot FROM public_alerts WHERE current=1 ORDER BY id"
                ):
                    checksum.update((fingerprint + snapshot).encode())
            return dict(
                import_s=imported - start,
                analysis_s=analyzed - imported,
                peak_mib=peak,
                repeat_s=repeated - analyzed,
                **{
                    k: sum(row[k] for row in stats)
                    for k in ("added", "duplicates", "rejected")
                },
                alerts=result["added"],
                matched=result["correlations"]["matched"],
                peers=result["events_with_peers"],
                snapshots=checksum.hexdigest(),
            )
        finally:
            engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("size", type=int, nargs="?")
    parser.add_argument("--scenario", choices=("audit", "mixed"), default="audit")
    args = parser.parse_args()
    if args.size:
        print(json.dumps(sample(args.size, args.scenario)))
    else:
        print(
            platform.platform(),
            platform.processor(),
            platform.python_version(),
            psutil.virtual_memory().total / 2**30,
            flush=True,
        )
        for size in (10000, 100000):
            rows = [
                json.loads(
                    subprocess.check_output(
                        [
                            sys.executable,
                            __file__,
                            str(size),
                            "--scenario",
                            args.scenario,
                        ]
                    )
                )
                for _ in range(3)
            ]
            assert all(row["snapshots"] == rows[0]["snapshots"] for row in rows)
            print(
                args.scenario,
                size,
                json.dumps(
                    {
                        key: statistics.median(r[key] for r in rows)
                        if key.endswith(("_s", "_mib"))
                        else value
                        for key, value in rows[0].items()
                    }
                ),
                flush=True,
            )
