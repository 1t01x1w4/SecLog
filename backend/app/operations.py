"""Aggregate views and administrator operations."""

import json
import sqlite3

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from .access import Change, NewUser, add_user, require_admin
from .case_access import scope
from .detection import RULES
from .evidence import DB, Page, Size
from .generations import alert_table
from .ledger import IntegrityError
from .policy import describe_rule, policies

router = APIRouter()
admin = [Depends(require_admin)]


class Settings(BaseModel):
    version: str = Field(max_length=20)
    enabled: bool
    minutes: int = Field(ge=0, le=1440)
    threshold: int = Field(ge=1, le=10000)


@router.get("/rules")
def rules(db: DB):
    return [describe_rule(db, r) for r in policies(db).values()]


@router.post("/rules/{rule}", dependencies=admin)
def update_rule(rule: str, body: Settings, db: DB):
    current = policies(db).get(rule)
    if not current:
        raise HTTPException(404, "规则不存在")
    if body.version != current["version"]:
        raise HTTPException(409, "规则已更新，请刷新后再保存")
    if (rule == "R03" and (body.threshold, body.minutes) != (1, 0)) or (
        rule != "R03" and body.minutes < 1
    ):
        raise HTTPException(422, "校验失败规则固定单次触发，其他规则窗口至少 1 分钟")
    if all(current[k] == getattr(body, k) for k in ("threshold", "minutes", "enabled")):
        raise HTTPException(409, "规则参数未变化")
    major, minor = current["version"].split(".")
    version = f"{major}.{int(minor) + 1}"
    db.insert(
        "INSERT INTO rule_versions(rule,version,enabled,threshold,minutes) VALUES(?,?,?,?,?)",
        rule,
        version,
        body.enabled,
        body.threshold,
        body.minutes,
    )
    db.run("UPDATE imports SET analyzed=0 WHERE analyzed=1")
    db.target = f"{rule} v{version} · {'启用' if body.enabled else '停用'} · {body.minutes} 分钟 / {body.threshold}"
    return describe_rule(db, policies(db)[rule])


@router.get("/users", dependencies=admin)
def users(db: DB):
    return db.rows("SELECT name,role,enabled,created FROM users ORDER BY created,name")


@router.post("/users", dependencies=admin)
def new_user(body: NewUser, db: DB):
    add_user(db, body, body.role)
    db.target = f"{body.name} · {body.role}"
    return {"name": body.name}


@router.post("/users/{name}", dependencies=admin)
def change_user(name: str, body: Change, db: DB):
    if name == db.actor:
        raise HTTPException(409, "不能变更自己的管理权限")
    db.one("SELECT name FROM users WHERE name=?", name)
    db.run(
        "UPDATE users SET role=?,enabled=? WHERE name=?",
        (body.role, body.enabled, name),
    )
    if body.role == "viewer":
        db.run("UPDATE case_members SET permission='read' WHERE username=?", (name,))
    db.run("DELETE FROM sessions WHERE username=?", (name,))
    db.target = f"{name} · {body.role} · {'启用' if body.enabled else '停用'}"
    return {"name": name}


@router.get("/audit/integrity", dependencies=admin)
def integrity(request: Request):
    with request.app.state.engine.connect() as conn:
        try:
            return conn.info["ledger"].check(conn)
        except IntegrityError as exc:
            return {"valid": False, "error": str(exc)}
        except (sqlite3.Error, OSError, ValueError, TypeError):
            return {"valid": False, "error": "无法读取或校验审计归档"}


@router.get("/audit/replica", dependencies=admin)
def archive_status(request: Request, db: DB):
    return dict(
        request.app.state.replica.status,
        total=db.run("SELECT coalesce(max(id),0) FROM audit_log").scalar(),
    )


@router.post("/audit/replica", dependencies=admin)
def sync_archive(request: Request, db: DB, background: BackgroundTasks):
    replica = request.app.state.replica
    if not replica.directory:
        raise HTTPException(409, "未配置异机归档")
    background.add_task(replica.wake.set)
    return {"scheduled": True}


@router.get("/audit", dependencies=admin)
def history(db: DB, page: Page = 1, size: Size = 20, actor: str = ""):
    where, args = (" WHERE actor=?", (actor,)) if actor else ("", ())
    return {
        "total": db.run("SELECT count(*) FROM audit_log" + where, args).scalar(),
        "items": db.rows(
            "SELECT * FROM audit_log" + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
            *args,
            size,
            (page - 1) * size,
        ),
    }


@router.get("/overview")
def overview(db: DB, source: str = ""):
    where, args = (" WHERE source=?", (source,)) if source else ("", ())
    visible, users = scope(db, "alerts")
    case_scope, members = scope(db, "cases")
    alerts = f" FROM {alert_table(db)} AS alerts WHERE current=1 AND {visible}" + (
        " AND source=?" if source else ""
    )
    alert_args = (*users, *args)
    breakdown = db.rows(
        "SELECT rule,count(*) n,sum(status='待研判') pending"
        + alerts
        + " GROUP BY rule",
        *alert_args,
    )
    totals = {r["rule"]: r["n"] for r in breakdown}
    links = {"matched": 0, "candidate": 0, "unmatched": 0, "conflict": 0}
    for row in db.rows("SELECT summary FROM analysis_state" + where, *args):
        for key, value in json.loads(row["summary"])["correlations"].items():
            links[key] += value
    return {
        "sources": db.rows(
            "SELECT kind,sum(added) n,sum(analyzed=0) pending FROM imports"
            + where
            + " GROUP BY kind",
            *args,
        ),
        "cases": db.rows(
            f"SELECT status,count(*) n FROM cases WHERE {case_scope}"
            + (" AND source=?" if source else "")
            + " GROUP BY status",
            *members,
            *args,
        ),
        "rules": [
            {"rule": k, "name": v[0], "n": totals.get(k, 0)} for k, v in RULES.items()
        ],
        "pending": sum(r["pending"] for r in breakdown),
        "trend": db.rows(
            "SELECT substr(triggered_at,1,10) day,count(*) n"
            + alerts
            + " GROUP BY day ORDER BY day DESC LIMIT 14",
            *alert_args,
        )[::-1],
        "links": links,
        "latest": db.rows(
            "SELECT id,rule,severity,source,triggered_at,status"
            + alerts
            + " ORDER BY triggered_at DESC,id DESC LIMIT 6",
            *alert_args,
        ),
    }
