import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import SpooledTemporaryFile
from typing import Annotated, BinaryIO

from fastapi import Depends, Request
from fastapi.responses import Response, StreamingResponse
from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from .access import audit
from .book import bundle
from .case_access import get_case
from .cases import case_info, history_counts
from .db import transaction
from .evidence import DB, case_total
from .report_data import formatters, main_rows, summarize, windows_rows

SECTIONS = (
    ("推断与影响", ("研判", "影响")),
    ("未知与证据缺口", ("证据缺口",)),
    ("建议措施", ("任务",)),
    ("已执行措施（模拟）", ("任务",)),
    ("结论与复核", ("结论", "复核")),
    ("补证与调查记录", ("笔记", "补证", "流转", "关联")),
)


def plain(value):
    value = " ".join(str(value).split())
    return re.sub(
        r"\S+@\S+|(?:\d{1,3}\.){3}\d{1,3}|(?:[\da-fA-F]{0,4}:){3,}[\da-fA-F:]+",
        "〔已隐藏〕",
        value,
    )


def clean(value):
    return re.sub(
        r"[^\w\u4e00-\u9fff ，。；、：！？（）→·,./〔〕-]",
        lambda m: f"&#{ord(m[0])};",
        plain(value),
    )


env = Environment(
    loader=FileSystemLoader(Path(__file__).parent),
    undefined=StrictUndefined,
    autoescape=select_autoescape(("html.j2",)),
    trim_blocks=True,
    lstrip_blocks=True,
)
env.filters["safe_text"] = clean


CHUNK_BYTES = 64 * 1024
PREVIEW_SIZE = 50
SPOOL_LIMIT = 1024 * 1024


def report_file():
    # Only the private file lives for the lifetime of the HTTP response.
    # FastAPI also closes it on a failed render or interrupted transfer.
    with SpooledTemporaryFile(max_size=SPOOL_LIMIT) as file:
        yield file


ReportFile = Annotated[BinaryIO, Depends(report_file, scope="request")]


def prepare_download(file, blocks):
    # Finish a consistent render within the function-scoped DB transaction.
    # A slow client can then consume the file without pinning any WAL frames.
    # Close the render generator on the same thread even if the spool fills.
    with closing(blocks):
        for block in blocks:
            file.write(block)
    file.seek(0)
    return iter(lambda: file.read(CHUNK_BYTES), b"")


def chunks(db, case, *, html=False, paged=False):
    html = html or paged
    cid = case["id"]
    total = case_total(db, cid)
    template = env.get_template("report.html.j2" if html else "report.md.j2")
    # An empty SQLite filename opens a disposable private database for the render.
    with closing(sqlite3.connect("")) as scratch:
        lengths, summary = summarize(db, cid, scratch)
        context = dict(
            sections=SECTIONS,
            c=case,
            total=total,
            events=main_rows(db, cid),
            windows_rows=windows_rows(db, cid) if summary["windows"] else (),
            states={"matched": "请求级匹配", "candidate": "候选", "conflict": "冲突"},
            **summary,
            **formatters(scratch, lengths, plain if html else clean),
        )
        if paged:
            yield from bundle(db, template, context, encode)
        else:
            yield from encode(template.generate(**context))


def encode(tokens):
    buffer = bytearray()
    for token in tokens:
        buffer.extend(token.encode())
        if len(buffer) >= CHUNK_BYTES:
            yield bytes(buffer)
            buffer.clear()
    if buffer:
        yield bytes(buffer)


def paged_report(cid: int, db: DB, request: Request, file: ReportFile):
    case = report_case(cid, db, request)
    return StreamingResponse(
        prepare_download(file, chunks(db, case, paged=True)),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="IR-{cid:03}.zip"'},
    )


def download(file, db, case, *, html=False):
    ext = "html" if html else "md"
    return StreamingResponse(
        prepare_download(file, chunks(db, case_info(db, case["id"]), html=html)),
        media_type="text/html" if html else "text/markdown",
        headers={
            "Content-Disposition": f'attachment; filename="IR-{case["id"]:03}.{ext}"'
        },
    )


def report_case(cid, db, request, preview=False):
    case = get_case(db, cid)
    with transaction(request.app.state.engine, True) as log:
        audit(
            log,
            request.state.user["name"],
            "预览报告" if preview else "请求报告",
            request.url.path,
        )
    return case


def html_report(cid: int, db: DB, request: Request, file: ReportFile):
    return download(file, db, report_case(cid, db, request), html=True)


def report(cid: int, db: DB, request: Request, file: ReportFile, preview: bool = False):
    case = report_case(cid, db, request, preview)
    if not preview:
        return download(file, db, case)
    counts = history_counts(db, cid)
    total = case_total(db, cid)
    if max(total, *counts.values()) > PREVIEW_SIZE:
        # Preview has no free text, identifiers of people, or mutable links.
        lines = [
            f"# IR-{cid:03} · 时间线预览",
            f"共 {total} 条主事件，{counts['alert_count']} 条告警，{counts['entry_count']} 条调查记录。",
            f"仅预览前 {min(PREVIEW_SIZE, total)} 条主事件。下载可获取完整报告。",
            "| UTC | 原事件 | 角色 | 操作 | 批次 / 位置 |",
            "|---|---|---|---|---|",
        ]
        for e in db.rows(
            """SELECT e.occurred_at_utc,e.source_event_id,t.role,e.action,e.outcome,r.import_id,r.row_no
            FROM case_timeline t JOIN events e ON e.id=t.event_id JOIN import_rows r ON r.event_id=e.id AND r.status='added'
            WHERE t.case_id=? AND t.position<=? ORDER BY t.position""",
            cid,
            PREVIEW_SIZE,
        ):
            lines.append(
                f"| {e['occurred_at_utc']} | {clean(e['source_event_id'])} | {e['role']} | {e['action']} {e['outcome']} | {e['import_id']} / {e['row_no']} |"
            )
        return Response("\n".join(lines), media_type="text/markdown")
    return download(file, db, case)
