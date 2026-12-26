from collections import defaultdict
from itertools import chain
from typing import Annotated

from fastapi import Depends, HTTPException, Query, Request

from .access import audit, identity
from .correlation import enrich
from .db import Store, transaction
from .peers import attach_peers
from .snapshots import blocks


def session(request: Request):
    with transaction(request.app.state.engine, request.method == "POST") as db:
        user = identity(db, request)
        if not user or user["role"] != request.state.user["role"]:
            raise HTTPException(403, "登录状态已变化")
        db.actor, db.role = user["name"], user["role"]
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


Page = Annotated[int, Query(ge=1, le=10000000)]
Size = Annotated[int, Query(ge=1, le=200)]


def rebuild_timeline(db, cid):
    """Only linking alerts changes case membership. Publish positions atomically."""
    db.run(
        """UPDATE cases SET force_utc=coalesce((SELECT utc FROM case_clock
        WHERE case_id=?),0) WHERE id=?""",
        (cid, cid),
    )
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
    if aid is not None:
        snapshots = db.rows(
            f"""SELECT alert_id,event_id,correlation,peers FROM alert_events
            WHERE alert_id=? AND event_id IN ({marks})
            AND (correlation IS NOT NULL OR peers IS NOT NULL) ORDER BY alert_id""",
            aid,
            *ids,
        )
    else:
        snapshots = case_snapshots(db, cid, rows)
    attach_peers(db, rows, snapshots)
    enrich(db, rows, snapshots)


def case_snapshots(db, cid, rows):
    # Use only pairs on this timeline page, independently verifying membership.
    pairs = (
        (int(alert), row["id"]) for row in rows for alert in row["alert_ids"].split(",")
    )
    snapshots = []
    for group in blocks(pairs, 400):
        values = ",".join("(?,?)" for _ in group)
        snapshots.extend(
            db.rows(
                f"""WITH visible(aid,eid) AS (VALUES {values})
            SELECT ae.alert_id,ae.event_id,ae.correlation,ae.peers FROM visible v
            CROSS JOIN case_alerts ca ON ca.case_id=? AND ca.alert_id=v.aid
            CROSS JOIN alert_events ae ON ae.alert_id=v.aid AND ae.event_id=v.eid
            WHERE ae.correlation IS NOT NULL OR ae.peers IS NOT NULL""",
                *chain.from_iterable(group),
                cid,
            )
        )
    return sorted(snapshots, key=lambda row: row["alert_id"])
