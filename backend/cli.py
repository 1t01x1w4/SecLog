import argparse
import os
from pathlib import Path

from app.access import audit
from app.batches import analyze, import_file
from app.db import database, transaction

parser = argparse.ArgumentParser(description="导入离线日志并重算该来源的告警")
parser.add_argument("file", type=Path)
parser.add_argument("--source", required=True)
parser.add_argument("--timezone", default="")
parser.add_argument(
    "--large",
    action="store_true",
    help="本地大文件模式，上限 512 MiB、200 万条，仅输出统计",
)
parser.add_argument("--full", action="store_true", help="强制全量重算")
parser.add_argument(
    "--kind", choices=["nginx", "audit", "linux", "windows"], default="audit"
)
parser.add_argument("--year", type=int, help="传统 Linux syslog 的原始年份")
args = parser.parse_args()
if args.kind not in ("nginx", "windows") and not args.timezone:
    parser.error("应用与 Linux 日志必须指定 --timezone")
root = Path(os.environ.get("SECLOG_DATA", Path(__file__).resolve().parents[1] / "var"))
engine = database(root)
try:
    with args.file.open("rb") as stream:
        print(
            import_file(
                engine,
                root,
                stream,
                args.source,
                args.timezone,
                args.kind,
                args.year,
                large=args.large,
                cli=True,
            )
        )
except (ValueError, OSError) as exc:
    parser.error(str(exc))
with transaction(engine, True) as db:
    print(analyze(db, args.source, full=args.full))
    audit(db, "[CLI]", "分析完成", args.source)
    if not args.large:
        for row in db.run(
            """SELECT a.rule,ae.role,e.source_event_id FROM alerts a JOIN alert_events ae ON a.id=ae.alert_id JOIN events e ON ae.event_id=e.id
    WHERE a.source=? AND a.current=1 ORDER BY a.id,e.occurred_at_utc,e.source_event_id""",
            (args.source,),
        ):
            print(*row)
