"""Case-local, bounded investigation history. Each request uses its own read snapshot."""

import json
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .case_access import get_case
from .han import short_han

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


@dataclass(frozen=True)
class Selection:
    table: str
    key: str
    where: str
    params: tuple
    unfiltered: bool
    exact_posting: str | None


def has_index(db):
    return (
        db.run(
            "SELECT 1 FROM sqlite_schema WHERE name='entry_fts' AND type='table'"
        ).scalar()
        == 1
    )


def dense_term(db, cid, term):
    # For near-universal terms the FTS join adds a lookup per row before
    # the exact count. Sample both ends of this case, at most 64 notes.
    for order in ("DESC", "ASC"):
        matches = db.run(
            f"""SELECT count(*) FROM (
                SELECT content FROM case_entries WHERE case_id=? ORDER BY id {order} LIMIT 32
            ) WHERE instr(lower(content),lower(?))>0""",
            (cid, term),
        ).scalar()
        if matches < 28:
            return False
    return True


def conditions(db, cid, source, query):
    table, key = "case_entries ce", "ce.id"
    clauses = ["ce.case_id=?"]
    params = [cid]
    exact_posting = None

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
        short = short_han(query.q)
        if (
            (short or len(query.q) >= 3)
            and has_index(db)
            and (short or len(clauses) > 1 or not dense_term(db, cid, query.q))
        ):
            # Drive the join from the ordered postings, including cursor seeks.
            # Bind a quoted phrase, never user-supplied FTS operators. Fold
            # ASCII only, as in the exact check below. JSON preserves NULs.
            if short:
                table = "entry_han CROSS JOIN case_entries ce ON ce.id=entry_han.rowid"
                key = "entry_han.rowid"
                posting = f'"{cid}x{query.q}"'
                if len(clauses) == 1:
                    exact_posting = posting
                add("entry_han MATCH ?", posting)
            else:
                table = "entry_fts CROSS JOIN case_entries ce ON ce.id=entry_fts.rowid"
                key = "entry_fts.rowid"
                phrase = json.dumps(query.q, ensure_ascii=False)[1:-1].replace(
                    '"', '""'
                )
                add("entry_fts MATCH lower(?)", f'scope:"[{cid}]" body:"{phrase}"')
        # Check candidates against separate values, never across field boundaries.
        clauses.append("""(instr(lower(ce.content),lower(?))>0 OR
            (ce.task IS NOT NULL AND EXISTS(SELECT 1 FROM json_each(ce.task)
            WHERE instr(lower(value),lower(?))>0)))""")
        params.extend((query.q, query.q))
    return Selection(
        table,
        key,
        " AND ".join(clauses),
        tuple(params),
        len(clauses) == 1,
        exact_posting,
    )


def decode(row):
    entry = dict(row)
    if entry["task"]:
        entry["task"] = json.loads(entry["task"])
    return entry


def start_page(db, selection, query):
    """Find the target's page with a count and at most one page of adjacent IDs."""
    table, where, params = selection.table, selection.where, selection.params
    key = query.locate
    if selection.unfiltered:
        total = (
            db.run("SELECT total FROM entry_totals WHERE case_id=?", params).scalar()
            or 0
        )
        if not key:
            return total, 1, None
        found = db.run(
            "SELECT 1 FROM case_entries WHERE case_id=? AND id=?", (*params, key)
        ).first()
        newer = db.run(
            "SELECT count(*) FROM case_entries WHERE case_id=? AND id>?", (*params, key)
        ).scalar()
    elif selection.exact_posting:
        # Each case-prefixed Han token occurs once per matching row and never
        # spans two fields. Only an otherwise unfiltered count can skip the join.
        # Hydration below always rechecks case membership and literal values.
        match = (selection.exact_posting,)
        total = db.run(
            "SELECT count(*) FROM entry_han WHERE entry_han MATCH ?", match
        ).scalar()
        if not key:
            return total, 1, None
        found = db.run(
            f"SELECT 1 FROM {table} WHERE {where} AND {selection.key}=?",
            (*params, key),
        ).first()
        newer = db.run(
            "SELECT count(*) FROM entry_han WHERE entry_han MATCH ? AND rowid>?",
            (*match, key),
        ).scalar()
    elif key:
        total, newer, found = db.run(
            f"""SELECT count(*),sum(ce.id>?),max(ce.id=?) FROM {table} WHERE {where}""",
            (key, key, *params),
        ).one()
    else:
        total = db.run(f"SELECT count(*) FROM {table} WHERE {where}", params).scalar()
        return total, 1, None
    if not found:
        raise HTTPException(404, "当前案件的筛选结果中没有这条记录")
    pages, offset = divmod(newer, query.size)
    top = db.run(
        f"""SELECT ce.id FROM {table} WHERE {where} AND {selection.key}>=?
        ORDER BY {selection.key} LIMIT 1 OFFSET ?""",
        (*params, key, offset),
    ).scalar_one()
    return total, pages + 1, top


def search_entries(db, cid, query):
    case = get_case(db, cid)
    selection = conditions(db, cid, case["source"], query)
    table, key = selection.table, selection.key
    where, params = selection.where, selection.params
    result = {}
    # Caller-provided boundaries may fall in an ID gap or outside the
    # filtered history. Check the opposite direction without a full count.
    if query.before or query.after:
        op = ">=" if query.before else "<="
        opposite = (
            db.run(
                f"SELECT 1 FROM {table} WHERE {where} AND {key}{op}? LIMIT 1",
                (*params, query.before or query.after),
            ).first()
            is not None
        )
    if query.before:
        where += f" AND {key}<?"
        params += (query.before,)
    elif query.after:
        where += f" AND {key}>?"
        params += (query.after,)
    else:
        total, page, top = start_page(db, selection, query)
        result.update(total=total, page=page)
        opposite = page > 1
        if top:
            where += f" AND {key}<=?"
            params += (top,)
    order = "ASC" if query.after else "DESC"
    rows = db.rows(
        f"""SELECT ce.*,e.source_event_id FROM {table}
        LEFT JOIN events e ON e.id=ce.event_id WHERE {where}
        ORDER BY {key} {order} LIMIT ?""",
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
