"""Local identities. Store only password verifiers and session digests."""

import hashlib
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr

from .db import now, transaction

Password = Annotated[SecretStr, Field(min_length=12, max_length=128)]
Name = Annotated[str, Field(pattern=r"^[\w-][\w.-]{0,39}$")]
Role = Literal["admin", "analyst", "viewer"]
SESSION_SECONDS = 8 * 3600
COOKIE = "seclog_session"
router = APIRouter(prefix="/api")


class Credentials(BaseModel):
    name: Name
    password: Password


class PasswordChange(BaseModel):
    current: Password
    replacement: Password


class Login(Credentials):
    setup: SecretStr | None = None


class NewUser(Credentials):
    role: Role


class Change(BaseModel):
    role: Role
    enabled: bool


def verifier(password, salt=None):
    salt = salt or secrets.token_hex(16)
    key = hashlib.scrypt(
        password.get_secret_value().encode(),
        salt=bytes.fromhex(salt),
        n=32768,
        r=8,
        p=3,
        maxmem=64 * 1024**2,
    )
    return salt + "." + key.hex()


def audit(db, actor, action, target="", status=200):
    db.insert(
        "INSERT INTO audit_log(recorded,actor,action,target,status) VALUES(?,?,?,?,?)",
        now(),
        actor,
        action,
        target,
        status,
    )


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def identity(db, request):
    return (
        db.run(
            """SELECT u.name,u.role FROM users u JOIN sessions s ON s.username=u.name
        WHERE s.digest=? AND s.expires>? AND u.enabled=1""",
            (token_hash(request.cookies.get(COOKIE, "")), int(time.time())),
        )
        .mappings()
        .first()
    )


def authorize(request: Request):
    with transaction(request.app.state.engine) as db:
        user = identity(db, request)
    if not user:
        raise HTTPException(401, "请登录")
    request.state.user = user
    if request.method != "GET" and user["role"] == "viewer":
        raise HTTPException(403, "只读账号不能修改数据")
    return user


def require_admin(user: Annotated[dict, Depends(authorize)]):
    if user["role"] != "admin":
        raise HTTPException(403, "需要管理员权限")


@router.get("/session")
def session_info(request: Request):
    with transaction(request.app.state.engine) as db:
        return {
            "user": identity(db, request),
            "initial": not db.run("SELECT 1 FROM users LIMIT 1").first(),
        }


def add_user(db, body, role):
    if db.run("SELECT 1 FROM users WHERE name=?", (body.name,)).first():
        raise HTTPException(409, "账号已存在")
    db.insert(
        "INSERT INTO users(name,password,role,created) VALUES(?,?,?,?)",
        body.name,
        verifier(body.password),
        role,
        now(),
    )


def check_limit(db, name):
    cutoff = (datetime.now(UTC) - timedelta(minutes=5)).isoformat(timespec="seconds")
    failures = db.run(
        """SELECT count(*) FROM audit_log WHERE action IN ('登录','修改口令')
        AND actor=? AND status IN (401,403) AND recorded>=?""",
        (name, cutoff),
    ).scalar()
    if failures >= 5:
        raise HTTPException(429, "口令验证失败次数过多，请稍后重试")


def matches(password, expected):
    return secrets.compare_digest(verifier(password, expected.split(".")[0]), expected)


@router.post("/password")
def change_password(body: PasswordChange, request: Request, response: Response):
    with transaction(request.app.state.engine, True) as db:
        user = identity(db, request)
        if not user:
            raise HTTPException(401, "请登录")
        name = user["name"]
        check_limit(db, name)
        expected = db.one("SELECT password FROM users WHERE name=?", name)["password"]
        if matches(body.current, expected):
            if body.current == body.replacement:
                raise HTTPException(422, "请使用不同的新口令")
            db.run(
                "UPDATE users SET password=? WHERE name=?",
                (verifier(body.replacement), name),
            )
            db.run("DELETE FROM sessions WHERE username=?", (name,))
            audit(db, name, "修改口令")
            response.delete_cookie(COOKIE)
            return {"ok": True}
        audit(db, name, "修改口令", status=403)
    raise HTTPException(403, "当前口令不正确")


@router.post("/login")
def login(body: Login, request: Request, response: Response):
    state = request.app.state
    name = body.name
    # Serialize bootstrap with login accounting. Never log submitted credentials.
    with transaction(state.engine, True) as db:
        check_limit(db, name)
        if (
            not db.run("SELECT 1 FROM users LIMIT 1").first()
            and body.setup
            and state.setup
            and secrets.compare_digest(
                body.setup.get_secret_value().encode(), state.setup.encode()
            )
        ):
            add_user(db, body, "admin")
            audit(db, name, "初始化管理员", name)
        row = db.run("SELECT * FROM users WHERE name=?", (name,)).mappings().first()
        expected = row["password"] if row else "0" * 32 + "." + "0" * 128
        if not matches(body.password, expected) or not row or not row["enabled"]:
            audit(db, name, "登录", status=401)
        else:
            raw = secrets.token_urlsafe(32)
            db.run(
                "DELETE FROM sessions WHERE expires<=? OR digest=?",
                (int(time.time()), token_hash(request.cookies.get(COOKIE, ""))),
            )
            db.insert(
                "INSERT INTO sessions VALUES(?,?,?)",
                token_hash(raw),
                name,
                int(time.time()) + SESSION_SECONDS,
            )
            audit(db, name, "登录")
            state.setup = None
            response.set_cookie(
                COOKIE,
                raw,
                max_age=SESSION_SECONDS,
                httponly=True,
                samesite="strict",
                secure=request.url.scheme == "https",
            )
            return {"name": name, "role": row["role"]}
    raise HTTPException(401, "账号、口令或初始化码不正确")


@router.post("/logout")
def logout(request: Request, response: Response):
    with transaction(request.app.state.engine, True) as db:
        user = identity(db, request)
        if user:
            db.run(
                "DELETE FROM sessions WHERE digest=?",
                (token_hash(request.cookies[COOKIE]),),
            )
            audit(db, user["name"], "退出")
    response.delete_cookie(COOKIE)
    return {"ok": True}
