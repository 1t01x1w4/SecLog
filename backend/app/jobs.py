"""One SQLite writer. Each completed job and its analysis commit together."""

import json
import logging
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException

from .access import audit
from .analysis import analyze
from .db import now, transaction
from .generations import recover
from .staging import InputsChanged, staged_analysis


def ensure_idle(db, source):
    if db.run(
        "SELECT 1 FROM jobs WHERE source=? AND state IN ('queued','running')",
        (source,),
    ).first():
        raise HTTPException(409, "该来源已有任务，请查看任务列表")


def enqueue(db, body):
    db.one("SELECT id FROM imports WHERE source=?", body.source)
    ensure_idle(db, body.source)
    num = db.insert(
        "INSERT INTO jobs(source,full,actor,state,created) VALUES(?,?,?,'queued',?)",
        body.source,
        body.full,
        db.actor,
        now(),
    )
    db.target = f"#{num} {body.source}"
    return {"id": num, "state": "queued"}


def run_job(engine, num):
    with transaction(engine, True, wait_for_writer=True) as db:
        job = db.one("SELECT * FROM jobs WHERE id=?", num)
        if job["state"] != "queued":
            return
        db.run("UPDATE jobs SET state='running',started=? WHERE id=?", (now(), num))
    actor = job["actor"]
    target = f"#{num} {job['source']}"
    try:
        with staged_analysis(engine, job, analyze) as (db, result):
            db.run(
                "UPDATE jobs SET state='done',finished=?,result=? WHERE id=?",
                (now(), json.dumps(result), num),
            )
            audit(db, actor, "分析完成", target)
    except Exception as exc:
        logging.getLogger(__name__).error(
            "Analysis job %s failed (%s)", num, type(exc).__name__
        )
        message = "分析失败，数据已回滚，请检查来源后重试"
        if isinstance(exc, PermissionError):
            message = "提交者权限已变更"
        elif isinstance(exc, InputsChanged):
            message = "分析期间来源或规则发生变化，结果未发布，请重试"
        with transaction(engine, True, wait_for_writer=True) as db:
            updated = db.run(
                "UPDATE jobs SET state='failed',finished=?,error=? WHERE id=? AND state='running'",
                (now(), message, num),
            )
            if updated.rowcount:
                audit(db, actor, "分析失败", target, 500)


def start_worker(engine):
    with engine.connect() as conn:
        recover(conn)
    with transaction(engine, True, wait_for_writer=True) as db:
        # A stopped process cannot have committed partial results.
        db.run("UPDATE jobs SET state='queued',started=NULL WHERE state='running'")
        pending = db.rows("SELECT id FROM jobs WHERE state='queued' ORDER BY id")
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="analysis")
    for job in pending:
        pool.submit(run_job, engine, job["id"])
    return pool
