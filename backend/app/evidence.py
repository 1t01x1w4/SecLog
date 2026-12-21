from collections import defaultdict
from typing import Annotated

from fastapi import Depends, HTTPException, Query, Request

from .access import audit, identity
from .correlation import enrich
from .db import Store, transaction
from .peers import attach_peers


def session(request: Request):
    with transaction(request.app.state.engine, request.method == "POST") as db:
        if request.method == "POST":
            user = identity(db, request)
            if not user or user["role"] != request.state.user["role"]:
                raise HTTPException(403, "登录状态已变化")
            db.actor = user["name"]
            db.target = request.url.path
        yield db
        if request.method == "POST":
            audit(
                db,
                db.actor,
                request.scope["endpoint"].__name__,
                db.target,
                202 if request.url.path == "/api/jobs" else 200,
            )


DB = Annotated[Store, Depends(session, scope="function")]


def alert(db, aid):
    return db.one("SELECT * FROM alerts WHERE id=?", aid)


Page = Annotated[int, Query(ge=1, le=10000000)]
Size = Annotated[int, Query(ge=1, le=200)]


def rebuild_timeline(db, cid):
    """Only linking alerts changes case membership. Publish positions atomically."""
    db.run("DELETE FROM case_timeline WHERE case_id=?", (cid,))
    db.run(
        """INSERT INTO case_timeline
        SELECT ca.case_id,row_number() OVER (
          PARTITION BY ca.case_id ORDER BY e.occurred_at_utc,e.source_event_id,e.id),
          e.id,CASE WHEN max(ae.role='触发') THEN '触发' ELSE '上下文' END,group_concat(ae.alert_id),
          CASE WHEN e.kind='audit' AND e.action='LOGIN' AND e.outcome='SUCCESS' AND e.actor_id<>''
               THEN e.actor_id END
        FROM case_alerts ca JOIN alert_events ae USING(alert_id)
        JOIN events e ON ae.event_id=e.id
        WHERE ca.case_id=? GROUP BY ca.case_id,e.id""",
        (cid,),
    )


def case_total(db, cid):
    return db.one(
        "SELECT coalesce(max(position),0) n FROM case_timeline WHERE case_id=?", cid
    )["n"]


def timeline(db, *, aid=None, cid=None, page=1, size=50):
    offset = (page - 1) * size
    if cid is not None:
        total = case_total(db, cid)
        rows = db.rows(
            """SELECT e.*,t.role,t.alert_ids,
            e.action='DOWNLOAD' AND EXISTS(
                SELECT 1 FROM case_timeline l WHERE l.case_id=t.case_id AND l.login_actor=e.actor_id
            ) AS has_login FROM case_timeline t
            JOIN events e ON e.id=t.event_id
            WHERE t.case_id=? AND t.position BETWEEN ? AND ? ORDER BY t.position""",
            cid,
            offset + 1,
            offset + size,
        )
    else:
        total = db.one("SELECT count(*) n FROM alert_events WHERE alert_id=?", aid)["n"]
        rows = db.rows(
            """SELECT e.*,ae.role,CAST(ae.alert_id AS TEXT) alert_ids FROM alert_events ae
            JOIN events e ON e.id=ae.event_id WHERE ae.alert_id=?
            ORDER BY e.occurred_at_utc,e.source_event_id,e.id LIMIT ? OFFSET ?""",
            aid,
            size,
            offset,
        )
    if rows:
        hydrate(db, rows, aid, cid)
    return {
        "events": rows,
        "event_total": total,
        "event_page": page,
        "event_size": size,
    }


def hydrate(db, rows, aid, cid):
    ids = [row["id"] for row in rows]
    marks = ",".join("?" for _ in ids)
    refs = defaultdict(list)
    for row in db.rows(
        f"""SELECT r.event_id,r.import_id,r.row_no,i.sha256,i.timezone,i.log_year
        FROM import_rows r JOIN imports i ON i.id=r.import_id
        WHERE r.event_id IN ({marks}) ORDER BY r.import_id,r.row_no""",
        *ids,
    ):
        refs[row["event_id"]].append(row)
    for row in rows:
        row["refs"] = refs[row["id"]]
    condition = (
        "alert_id=?"
        if aid is not None
        else "alert_id IN (SELECT alert_id FROM case_alerts WHERE case_id=?)"
    )
    snapshots = db.rows(
        f"""SELECT alert_id,event_id,correlation,peers FROM alert_events
        WHERE {condition} AND event_id IN ({marks}) AND (correlation IS NOT NULL OR peers IS NOT NULL)
        ORDER BY alert_id""",
        aid if aid is not None else cid,
        *ids,
    )
    attach_peers(db, rows, snapshots)
    enrich(db, rows, snapshots)
