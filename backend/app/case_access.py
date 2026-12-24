"""Case scope for authenticated requests. Local maintenance has no web principal."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .access import Name, require_admin
from .evidence import DB
from .generations import alert_table

router = APIRouter(dependencies=[Depends(require_admin)])


class Grant(BaseModel):
    username: Name
    permission: Literal["read", "edit", "remove"]


def scope(db, table):
    if db.actor is None or db.role == "admin":
        return "1", ()
    if table == "cases":
        return "id IN (SELECT case_id FROM case_members WHERE username=?)", (db.actor,)
    if table == "alerts":
        return (
            """NOT EXISTS (SELECT 1 FROM case_alerts ca WHERE ca.alert_id=alerts.id
            AND NOT EXISTS (SELECT 1 FROM case_members m WHERE m.case_id=ca.case_id AND m.username=?))""",
            (db.actor,),
        )
    raise ValueError(table)


def alert(db, aid):
    where, args = scope(db, "alerts")
    return db.one(
        f"SELECT * FROM {alert_table(db)} AS alerts WHERE id=? AND {where}", aid, *args
    )


def get_case(db, cid, *, edit=False):
    if db.actor is None or db.role == "admin":
        return dict(db.one("SELECT * FROM cases WHERE id=?", cid), can_edit=True)
    row = db.one(
        """SELECT c.*,m.permission FROM cases c JOIN case_members m
        ON c.id=m.case_id WHERE c.id=? AND m.username=?""",
        cid,
        db.actor,
    )
    row["can_edit"] = row.pop("permission") == "edit" and db.role == "analyst"
    if edit and not row["can_edit"]:
        raise HTTPException(403, "当前账号仅可查阅此案件")
    return row


@router.get("/cases/{cid}/members")
def members(cid: int, db: DB):
    get_case(db, cid)
    return db.rows(
        """SELECT u.name,u.role,u.enabled,coalesce(m.permission,'remove') permission
        FROM users u LEFT JOIN case_members m ON u.name=m.username AND m.case_id=?
        WHERE u.role!='admin' ORDER BY u.name""",
        cid,
    )


@router.post("/cases/{cid}/members")
def change_member(cid: int, body: Grant, db: DB):
    get_case(db, cid)
    user = db.one("SELECT role,enabled FROM users WHERE name=?", body.username)
    if body.permission == "remove":
        db.run(
            "DELETE FROM case_members WHERE case_id=? AND username=?",
            (cid, body.username),
        )
    else:
        if (
            not user["enabled"]
            or user["role"] == "admin"
            or (body.permission == "edit" and user["role"] != "analyst")
        ):
            raise HTTPException(422, "授权与账号状态或角色不符")
        db.run(
            """INSERT INTO case_members VALUES(?,?,?) ON CONFLICT(case_id,username)
            DO UPDATE SET permission=excluded.permission""",
            (cid, body.username, body.permission),
        )
    db.target = f"#{cid} · {body.username} · {body.permission}"
    return members(cid, db)
