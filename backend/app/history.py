"""Case-local, bounded investigation history. Each request uses its own read snapshot."""

import json
from datetime import date, timedelta
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .case_access import get_case

HISTORY_SIZE = 25
Id = Annotated[int, Field(ge=1, le=9223372036854775807)]
Kind = Literal[
    "笔记", "研判", "影响", "证据缺口", "补证", "结论", "任务", "复核", "关联", "流转"
]


class Search(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    size: int = Field(default=HISTORY_SIZE, ge=1, le=200)
    before: Id | None = None
    after: Id | None = None
    through: Id | None = None
    locate: Id | None = None
    kind: Kind | None = None
    author: str = Field(default="", max_length=100)
    q: str = Field(default="", max_length=120)
    cited: bool | None = None
    source_event_id: str = Field(default="", max_length=256)
    start: date | None = None
    end: date | None = None

    @model_validator(mode="after")
    def valid_range(self):
        if sum(v is not None for v in (self.before, self.after, self.locate)) > 1:
            raise ValueError("choose one cursor")
        if self.start and self.end and self.start > self.end:
            raise ValueError("invalid interval")
        return self


def conditions(cid, source, query):
    clauses = ["ce.case_id=?"]
    params = [cid]

    def add(sql, value):
        clauses.append(sql)
        params.append(value)

    if query.kind:
        add("ce.kind=?", query.kind)
    if query.author:
        add("ce.author=?", query.author)
    if query.through:
        add("ce.id<=?", query.through)
    if query.start:
        add("ce.recorded_at>=?", query.start.isoformat())
    if query.end and query.end < date.max:
        add("ce.recorded_at<?", (query.end + timedelta(days=1)).isoformat())
    if query.cited is not None:
        clauses.append(
            "ce.event_id IS NOT NULL" if query.cited else "ce.event_id IS NULL"
        )
    if query.source_event_id:
        clauses.append(
            "ce.event_id=(SELECT id FROM events WHERE source=? AND source_event_id=?)"
        )
        params.extend((source, query.source_event_id))
    if query.q:
        # Literal substring search, including task values, never JSON field names.
        clauses.append("""(instr(lower(ce.content),lower(?))>0 OR
            (ce.task IS NOT NULL AND EXISTS(SELECT 1 FROM json_each(ce.task)
            WHERE instr(lower(value),lower(?))>0)))""")
        params.extend((query.q, query.q))
    return " AND ".join(clauses), tuple(params)


def decode(row):
    entry = dict(row)
    if entry["task"]:
        entry["task"] = json.loads(entry["task"])
    return entry


def start_page(db, where, params, query):
    """Find the target's page with a count and at most one page of adjacent IDs."""
    if not query.locate:
        total = db.run(
            f"SELECT count(*) FROM case_entries ce WHERE {where}", params
        ).scalar()
        return total, 1, None
    key = query.locate
    total, newer, found = db.run(
        f"""SELECT count(*),sum(ce.id>?),max(ce.id=?) FROM case_entries ce WHERE {where}""",
        (key, key, *params),
    ).one()
    if not found:
        raise HTTPException(404, "当前案件的筛选结果中没有这条记录")
    pages, offset = divmod(newer, query.size)
    top = db.run(
        f"""SELECT ce.id FROM case_entries ce WHERE {where} AND ce.id>=?
        ORDER BY ce.id LIMIT 1 OFFSET ?""",
        (*params, key, offset),
    ).scalar_one()
    return total, pages + 1, top


def search_entries(db, cid, query):
    case = get_case(db, cid)
    where, params = conditions(cid, case["source"], query)
    result = {}
    # Caller-provided boundaries may fall in an ID gap or outside the
    # filtered history. Check the opposite direction without a full count.
    if query.before or query.after:
        op = ">=" if query.before else "<="
        opposite = (
            db.run(
                f"SELECT 1 FROM case_entries ce WHERE {where} AND ce.id{op}? LIMIT 1",
                (*params, query.before or query.after),
            ).first()
            is not None
        )
    if query.before:
        where += " AND ce.id<?"
        params += (query.before,)
    elif query.after:
        where += " AND ce.id>?"
        params += (query.after,)
    else:
        total, page, top = start_page(db, where, params, query)
        result.update(total=total, page=page)
        opposite = page > 1
        if top:
            where += " AND ce.id<=?"
            params += (top,)
    order = "ASC" if query.after else "DESC"
    rows = db.rows(
        f"""SELECT ce.*,e.source_event_id FROM case_entries ce
        LEFT JOIN events e ON e.id=ce.event_id WHERE {where}
        ORDER BY ce.id {order} LIMIT ?""",
        *params,
        query.size + 1,
    )
    more = len(rows) > query.size
    items = [decode(row) for row in rows[: query.size]]
    if not query.after:
        items.reverse()
    # Windows retain the original ascending order. Freeze the newest entry
    # when paging back towards the top while other investigators add notes.
    newer, older = (more, opposite) if query.after else (opposite, more)
    return dict(
        **result,
        items=items,
        next_before=items[0]["id"] if items and older else None,
        next_after=items[-1]["id"] if items and newer else None,
        through=query.through
        or db.run("SELECT max(id) FROM case_entries WHERE case_id=?", (cid,)).scalar(),
    )
