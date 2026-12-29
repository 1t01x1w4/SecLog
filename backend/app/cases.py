from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from .case_access import alert, get_case, scope
from .db import now
from .evidence import DB, Page, Size, rebuild_timeline, timeline
from .generations import alert_table
from .history import HISTORY_SIZE, Search, decode, search_entries

router = APIRouter()
Short = Annotated[str, Field(min_length=1, max_length=100)]
Note = Annotated[str, Field(min_length=1, max_length=2000)]


class Record(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class Signed(Record):
    author: Short
    reason: Note


class Review(Signed):
    status: Literal["正常业务", "待调查"]


class Link(Signed):
    alert_ids: list[int] = Field(min_length=1, max_length=50)


class Create(Link):
    title: Short
    owner: Short


class Transition(Signed):
    status: str


class Task(Record):
    target: Short
    owner: Short
    approval: Literal["待批准", "已批准", "未批准"]
    executed_at: str = Field(default="", max_length=32)
    result: str = Field(default="", max_length=500)
    verification: str = Field(default="", max_length=500)


class Entry(Record):
    author: Short
    kind: Literal["笔记", "研判", "影响", "证据缺口", "补证", "结论", "任务", "复核"]
    content: Note
    event_id: int | None = None
    task: Task | None = None


FLOW = {
    "调查中": ["待处置", "待补证", "待复核"],
    "待补证": ["调查中", "待处置", "待复核"],
    "待处置": ["调查中", "待补证", "待复核"],
    "待复核": ["调查中", "待补证", "待处置", "已关闭"],
    "已关闭": ["调查中"],
}


def require(ok, message):
    if not ok:
        raise HTTPException(409, message)


def log(db, cid, kind, author, content, event_id=None, task=None):
    db.insert(
        "INSERT INTO case_entries(case_id,kind,author,recorded_at,content,event_id,task) VALUES(?,?,?,?,?,?,?)",
        cid,
        kind,
        author,
        now(),
        content,
        event_id,
        task,
    )


def record_review(db, aid, body, status):
    db.insert(
        "INSERT INTO reviews(alert_id,status,author,recorded_at,reason) VALUES(?,?,?,?,?)",
        aid,
        status,
        db.actor or body.author,
        now(),
        body.reason,
    )
    db.run("UPDATE alerts SET status=? WHERE id=?", (status, aid))


@router.post("/alerts/{aid}/review")
def review(aid: int, body: Review, db: DB):
    item = alert(db, aid)
    require(item["current"] and item["status"] != "已建案", "历史或已建案告警不能改判")
    record_review(db, aid, body, body.status)
    return alert(db, aid)


@router.get("/cases")
def cases(db: DB):
    where, args = scope(db, "cases")
    if not args:
        return db.rows("SELECT *,1 AS can_edit FROM cases ORDER BY id DESC")
    return db.rows(
        f"""SELECT *, (SELECT permission='edit' FROM case_members
        WHERE username=? AND case_id=cases.id) AND ? AS can_edit
        FROM cases WHERE {where} ORDER BY id DESC""",
        db.actor,
        db.role == "analyst",
        *args,
    )


@router.get("/cases/{cid}")
def detail(cid: int, db: DB, page: Page = 1, size: Size = 50):
    case = get_case(db, cid)
    return dict(
        **case,
        next=FLOW[case["status"]],
        **history_counts(db, cid),
        alerts=history_page(db, cid, "alerts")["items"],
        entries=history_page(db, cid, "entries")["items"],
        **timeline(db, cid=cid, page=page, size=size),
    )


@router.get("/cases/{cid}/timeline")
def timeline_page(cid: int, db: DB, page: Page = 1, size: Size = 50):
    get_case(db, cid)
    return timeline(db, cid=cid, page=page, size=size)


@router.get("/cases/{cid}/entries/{entry_id}/timeline")
def cited_timeline(cid: int, entry_id: int, db: DB, size: Size = 50):
    get_case(db, cid)
    if not 1 <= entry_id <= 9223372036854775807:
        raise HTTPException(422, "记录编号无效")
    row = db.one(
        """SELECT t.position, t.event_id FROM case_entries ce
        JOIN case_timeline t ON t.case_id=ce.case_id AND t.event_id=ce.event_id
        WHERE ce.case_id=? AND ce.id=?""",
        cid,
        entry_id,
    )
    page = (row["position"] - 1) // size + 1
    return dict(focus_id=row["event_id"], **timeline(db, cid=cid, page=page, size=size))


Section = Literal["alerts", "entries"]


def history_rows(db, cid, section, *, before=None, limit=None):
    if section == "alerts":
        key = "ca.alert_id"
        query = f"""SELECT a.* FROM case_alerts ca CROSS JOIN {alert_table(db)} a
            ON a.id=ca.alert_id WHERE ca.case_id=?"""
    else:
        key = "ce.id"
        query = """SELECT ce.*,e.source_event_id FROM case_entries ce
            LEFT JOIN events e ON ce.event_id=e.id WHERE ce.case_id=?"""
    params = [cid]
    if before is not None:
        query += f" AND {key}<?"
        params.append(before)
    query += f" ORDER BY {key}"
    if limit is not None:
        query += " DESC LIMIT ?"
        params.append(limit)
    for row in db.run(query, tuple(params)).mappings():
        yield decode(row) if section == "entries" else dict(row)


def case_alerts(db, cid):
    return history_rows(db, cid, "alerts")


def case_entries(db, cid):
    return history_rows(db, cid, "entries")


def history_page(db, cid, section, before=None, size=HISTORY_SIZE):
    rows = list(history_rows(db, cid, section, before=before, limit=size + 1))
    more = len(rows) > size
    # Preserve the original ascending order within a window. Never use OFFSET.
    items = rows[:size][::-1]
    return {"items": items, "next_before": items[0]["id"] if more else None}


@router.get("/cases/{cid}/history/{section}")
def history(cid: int, section: Section, db: DB, query: Annotated[Search, Query()]):
    if section == "entries":
        return search_entries(db, cid, query)
    get_case(db, cid)
    if query.model_dump(exclude_defaults=True, exclude={"size", "before"}):
        raise HTTPException(422, "调查筛选条件仅适用于调查历史")
    return history_page(db, cid, section, query.before, query.size)


def history_counts(db, cid):
    return db.one(
        """SELECT (SELECT count(*) FROM case_alerts WHERE case_id=?) AS alert_count,
        coalesce((SELECT total FROM entry_totals WHERE case_id=?),0) AS entry_count""",
        cid,
        cid,
    )


def case_info(db, cid):
    case = get_case(db, cid)
    return dict(
        **case,
        alerts=list(case_alerts(db, cid)),
        entries=list(case_entries(db, cid)),
        next=FLOW[case["status"]],
    )


def link(db, cid, body):
    case = get_case(db, cid, edit=True)
    require(case["status"] in ("调查中", "待补证", "待处置"), "请先返回调查阶段")
    for aid in body.alert_ids:
        item = alert(db, aid)
        require(
            item["current"]
            and item["status"] in ("待研判", "待调查")
            and item["source"] == case["source"],
            "需选择同源且尚待调查的当前告警",
        )
        db.insert("INSERT INTO case_alerts VALUES(?,?)", cid, aid)
        record_review(db, aid, body, "已建案")
    log(
        db,
        cid,
        "关联",
        db.actor or body.author,
        f"告警 {', '.join(map(str, body.alert_ids))} · {body.reason}",
    )
    rebuild_timeline(db, cid)
    return detail(cid, db)


@router.post("/cases")
def create(body: Create, db: DB):
    source = alert(db, body.alert_ids[0])["source"]
    cid = db.insert(
        "INSERT INTO cases(title,owner,source,created_at) VALUES(?,?,?,?)",
        body.title,
        body.owner,
        source,
        now(),
    )
    if db.actor and db.role != "admin":
        db.run("INSERT INTO case_members VALUES(?,?,'edit')", (cid, db.actor))
    db.target = f"/api/cases/{cid}"
    return link(db, cid, body)


@router.post("/cases/{cid}/alerts")
def attach(cid: int, body: Link, db: DB):
    return link(db, cid, body)


@router.post("/cases/{cid}/entries")
def append(cid: int, body: Entry, db: DB, page: Page = 1, size: Size = 50):
    case = get_case(db, cid, edit=True)
    require(case["status"] != "已关闭", "关闭后须先重开")
    if body.event_id is not None:
        db.one(
            "SELECT 1 FROM case_timeline WHERE case_id=? AND event_id=?",
            cid,
            body.event_id,
        )
    if body.kind == "复核":
        require(case["status"] == "待复核", "请先提交复核")
    db.target = f"/api/cases/{cid}/entries · {body.kind}"
    task = body.task
    require((body.kind == "任务") == bool(task), "任务字段不完整或类型不符")
    if task and (task.executed_at or task.result):
        from datetime import datetime

        require(
            task.approval == "已批准"
            and task.executed_at
            and task.result
            and task.verification,
            "模拟执行需批准、时间、结果与复核依据",
        )
        try:
            dt = datetime.fromisoformat(task.executed_at)
        except ValueError:
            raise HTTPException(422, "执行时间无效") from None
        require(dt.tzinfo, "执行时间需包含时区")
    log(
        db,
        cid,
        body.kind,
        db.actor or body.author,
        body.content,
        body.event_id,
        task.model_dump_json() if task else None,
    )
    return detail(cid, db, page, size)


@router.post("/cases/{cid}/transitions")
def transition(cid: int, body: Transition, db: DB, page: Page = 1, size: Size = 50):
    old = get_case(db, cid, edit=True)["status"]
    require(body.status in FLOW[old], "状态转换无效")
    if body.status == "已关闭":
        cited = db.run(
            "SELECT 1 FROM case_entries WHERE case_id=? AND event_id IS NOT NULL LIMIT 1",
            (cid,),
        ).first()
        require(cited, "缺少证据引用")
        concluded = db.run(
            """SELECT 1 FROM case_entries WHERE case_id=? AND kind='结论' AND id>(
                SELECT max(id) FROM case_entries WHERE case_id=? AND kind='关联') LIMIT 1""",
            (cid, cid),
        ).first()
        require(concluded, "需对当前证据填写结论")
        last = db.one(
            "SELECT kind FROM case_entries WHERE case_id=? ORDER BY id DESC LIMIT 1",
            cid,
        )
        require(last["kind"] == "复核", "请先对本轮最新记录进行复核")
    db.target = f"/api/cases/{cid} · {old} → {body.status}"
    db.run("UPDATE cases SET status=? WHERE id=?", (body.status, cid))
    log(
        db,
        cid,
        "流转",
        db.actor or body.author,
        f"{old} → {body.status} · {body.reason}",
    )
    return detail(cid, db, page, size)
