import re
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from .access import audit
from .book import bundle, volumes
from .case_access import get_case
from .cases import case_info, history_counts
from .db import transaction
from .evidence import case_total, session
from .report_data import formatters, main_rows, summarize, windows_rows
from .spool import OutputSpool, ReportSpace, SpaceExhausted
from .transfer import CHUNK_BYTES, Transfer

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


EARLY_ROWS = 4096
PREVIEW_SIZE = 50
SPOOL_LIMIT = 1024 * 1024


def report_file(space=None):
    with closing(OutputSpool(space or ReportSpace(), SPOOL_LIMIT)) as file:
        yield file


def prepare_download(file, blocks):
    # Finish small reports inside the producer's transaction.
    # A slow client can then consume the file without pinning any WAL frames.
    # Close the render generator on the same thread even if the spool fills.
    with closing(blocks):
        for block in blocks:
            file.write(block)
    return iter(lambda: file.read(CHUNK_BYTES), b"")


def delivery(request: Request):
    with (
        contextmanager(report_file)(request.app.state.report_space) as file,
        closing(Transfer(file)) as transfer,
    ):
        yield transfer


Delivery = Annotated[Transfer, Depends(delivery, scope="request")]


def chunks(db, case, *, html=False, paged=False, overview=None, space=None):
    cid = case["id"]

    def pages(scratch):
        template = env.get_template(
            "report.html.j2" if html or paged else "report.md.j2"
        )
        # Begin the full redaction pass only after the numeric overview.
        with ExitStack() as cursors:
            lengths, summary = summarize(db, cid, scratch)
            # A disconnected client may stop mid-page, before SQLite has
            # exhausted these results. Finalize them before returning the DB.
            events = cursors.enter_context(closing(main_rows(db, cid)))
            windows = ()
            if summary["windows"]:
                windows = cursors.enter_context(closing(windows_rows(db, cid)))
            context = dict(
                sections=SECTIONS,
                c=case if paged or "entries" in case else case_info(db, cid),
                total=case_total(db, cid),
                events=events,
                windows_rows=windows,
                states={
                    "matched": "请求级匹配",
                    "candidate": "候选",
                    "conflict": "冲突",
                },
                early=bool(overview and not paged),
                **summary,
                **formatters(scratch, lengths, plain if html or paged else clean),
            )
            if paged:
                yield from volumes(db, template, context)
            else:
                yield None, template.generate(**context)

    with (
        (space or ReportSpace()).scratch() as scratch,
        closing(pages(scratch)) as documents,
    ):
        if paged:
            yield from bundle(documents, encode, overview)
            return
        if overview:
            if html:
                yield (
                    env.get_template("report_start.html.j2")
                    .render(description=overview)
                    .encode()
                )
            else:
                yield f"# IR-{cid:03} · 调查报告\n\n{overview}\n\n".encode()
        for _, tokens in documents:
            yield from encode(tokens)


def encode(tokens):
    buffer = bytearray()
    for token in tokens:
        buffer.extend(token.encode())
        if len(buffer) >= CHUNK_BYTES:
            yield bytes(buffer)
            buffer.clear()
    if buffer:
        yield bytes(buffer)


def render(transfer, db, case, *, html=False, paged=False):
    # Reserve before the first byte so capacity failures have an HTTP status.
    cid = case["id"]
    total = case_total(db, cid)
    counts = history_counts(db, cid)
    if max(total, *counts.values()) < EARLY_ROWS:
        return prepare_download(
            transfer.file,
            chunks(db, case, html=html, paged=paged, space=transfer.file.space),
        )

    # Before redaction, only numeric fields and fixed instructions may be released.
    overview = (
        f"IR-{cid:03} 共 {total} 条主事件，{counts['alert_count']} 条告警，"
        f"{counts['entry_count']} 条调查记录。"
    )
    if paged:
        overview += "\n解压全部文件后，打开 index.html 查阅目录和完整报告。\n"
    with (
        db.interrupt_on(transfer.cancelled),
        closing(
            chunks(
                db,
                case,
                html=html,
                paged=paged,
                overview=overview,
                space=transfer.file.space,
            )
        ) as blocks,
    ):
        for block in blocks:
            if transfer.cancelled.is_set():
                return
            transfer.write(block)


def download(cid, request, transfer, ext, *, preview=False):
    def produce():
        # Authorization and the entire render share a single worker-owned snapshot.
        with contextmanager(session)(request) as db:
            case = report_case(cid, db, request, preview)
            if preview and (response := preview_report(cid, db)):
                return response
            return render(transfer, db, case, html=ext == "html", paged=ext == "zip")

    try:
        stream = transfer.start(request.app.state.exports, produce)
    except SpaceExhausted as exc:
        raise HTTPException(507, "报告临时空间不足，请稍后重试") from exc
    if isinstance(stream, Response):
        return stream
    return StreamingResponse(
        transfer.http_body(stream) if transfer.size else stream,
        media_type={
            "zip": "application/zip",
            "html": "text/html",
            "md": "text/markdown",
        }[ext],
        headers={"Content-Disposition": f'attachment; filename="IR-{cid:03}.{ext}"'},
    )


def paged_report(cid: int, request: Request, transfer: Delivery):
    return download(cid, request, transfer, "zip")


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


def html_report(cid: int, request: Request, transfer: Delivery):
    return download(cid, request, transfer, "html")


def report(cid: int, request: Request, transfer: Delivery, preview: bool = False):
    return download(cid, request, transfer, "md", preview=preview)


def preview_report(cid, db):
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
