from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field

from .batches import analyze, import_file, verify_file
from .cases import router as case_router
from .correlation import enrich
from .evidence import DB, Page, Size, alert, describe, timeline
from .peers import attach_peers
from .reports import html_report, report

router = APIRouter(prefix="/api")
router.include_router(case_router)
router.get("/cases/{cid}/report.md")(report)
router.get("/cases/{cid}/report.html")(html_report)
Source = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,64}$")]


class Analysis(BaseModel):
    source: Source
    full: bool = False


@router.post("/imports")
def upload(
    request: Request,
    file: UploadFile,
    source: Annotated[Source, Form()],
    timezone: Annotated[str, Form(max_length=64)] = "",
    kind: Annotated[Literal["audit", "nginx", "linux", "windows"], Form()] = "audit",
    year: Annotated[int | None, Form(ge=1000, le=9997)] = None,
):
    state = request.app.state
    try:
        return import_file(
            state.engine, state.root, file.file, source, timezone, kind, year
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/imports")
def batches(db: DB):
    return db.rows(
        "SELECT id,source,kind,timezone,log_year,sha256,added,duplicates,rejected,conflicts,ignored,received_at,analyzed FROM imports ORDER BY id DESC"
    )


@router.get("/imports/{bid}/integrity")
def integrity(bid: int, db: DB, request: Request):
    try:
        return verify_file(db, request.app.state.root, bid)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("/imports/{bid}/issues")
def issues(bid: int, db: DB, page: Page = 1):
    return db.rows(
        "SELECT row_no,status,reason FROM import_rows WHERE import_id=? AND status IN ('rejected','conflicts','ignored') ORDER BY row_no LIMIT 100 OFFSET ?",
        bid,
        (page - 1) * 100,
    )


@router.post("/analyses")
def recalculate(body: Analysis, db: DB):
    return analyze(db, body.source, full=body.full)


def filtered(db, table, filters, stamp, start, end, page, size):
    clauses, values = [], []
    for column, value in filters.items():
        if value is not None and value != "":
            clauses.append(column + "=?")
            values.append(value)
    for op, bound in [(">=", start), ("<=", end)]:
        if bound:
            if not bound.tzinfo:
                raise HTTPException(422, "筛选时间需带时区")
            clauses.append(stamp + op + "?")
            values.append(bound.astimezone(UTC).isoformat(timespec="microseconds"))
    # All identifiers are fixed by the callers.
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    total = db.one(f"SELECT count(*) n FROM {table}" + where, *values)["n"]
    rows = db.rows(
        f"SELECT * FROM {table}{where} ORDER BY {stamp} DESC,id DESC LIMIT ? OFFSET ?",
        *values,
        size,
        (page - 1) * size,
    )
    return {"total": total, "items": rows}


@router.get("/events")
def events(
    db: DB,
    source: str = "",
    user: str = "",
    kind: Literal["audit", "linux", "windows"] | None = None,
    event_code: Annotated[int | None, Query(ge=0, le=65535)] = None,
    logon_type: Annotated[int | None, Query(ge=0, le=65535)] = None,
    host: str = "",
    ip: str = "",
    action: str = "",
    request_id: str = "",
    start: datetime | None = None,
    end: datetime | None = None,
    page: Page = 1,
    size: Size = 50,
):
    result = filtered(
        db,
        "events",
        {
            "source": source,
            "actor_id": user,
            "kind": kind,
            "host": host.lower(),
            "event_code": event_code,
            "logon_type": logon_type,
            "observed_ip": ip,
            "action": action.upper(),
            "request_id": request_id,
        },
        "occurred_at_utc",
        start,
        end,
        page,
        size,
    )

    attach_peers(db, result["items"])
    enrich(db, result["items"])
    return result


@router.get("/gateway")
def gateway(
    db: DB,
    source: str = "",
    request_id: str = "",
    ip: str = "",
    status: int | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    page: Page = 1,
    size: Size = 50,
):
    result = filtered(
        db,
        "gateway",
        {
            "source": source,
            "request_id": request_id,
            "observed_ip": ip,
            "status": status,
        },
        "occurred_at_utc",
        start,
        end,
        page,
        size,
    )
    rows = result["items"]
    if rows:
        lookup = {row["id"]: row for row in rows}
        for row in rows:
            row.pop("identity")
            row["refs"] = []
        marks = ",".join("?" for _ in rows)
        for ref in db.rows(
            f"""SELECT r.gateway_id,r.import_id,r.row_no,i.sha256 FROM import_rows r
            JOIN imports i ON i.id=r.import_id WHERE r.gateway_id IN ({marks}) ORDER BY r.import_id,r.row_no""",
            *lookup,
        ):
            lookup[ref["gateway_id"]]["refs"].append(ref)
    return result


@router.get("/alerts")
def queue(
    db: DB,
    source: str = "",
    rule: str = "",
    status: str = "",
    history: bool = False,
    start: datetime | None = None,
    end: datetime | None = None,
    page: Page = 1,
    size: Size = 50,
):
    result = filtered(
        db,
        "alerts",
        {
            "source": source,
            "rule": rule,
            "status": status,
            "current": None if history else 1,
        },
        "triggered_at",
        start,
        end,
        page,
        size,
    )
    result["items"] = [describe(a) for a in result["items"]]
    return result


@router.get("/alerts/{aid}")
def evidence(aid: int, db: DB, page: Page = 1, size: Size = 50):
    return dict(
        **describe(alert(db, aid)),
        **timeline(db, aid=aid, page=page, size=size),
        reviews=db.rows("SELECT * FROM reviews WHERE alert_id=? ORDER BY id", aid),
    )
