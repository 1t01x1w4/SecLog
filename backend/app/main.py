import asyncio
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .access import audit
from .access import router as access_router
from .api import router
from .db import database, transaction
from .ingest import MAX_SIZE
from .jobs import start_worker
from .replica import Replica
from .spool import ReportSpace

ROOT = Path(__file__).resolve().parents[2]


def create_app(root=None, *, archive_dir=None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.root = root or Path(os.environ.get("SECLOG_DATA", ROOT / "var"))
        app.state.report_space = ReportSpace.from_env()
        app.state.engine = database(app.state.root)
        # Queue bursts asynchronously before a sync dependency borrows a
        # thread and connection. Leave pool capacity for readers and jobs.
        app.state.writes = asyncio.Semaphore(10)
        with transaction(app.state.engine) as db:
            directory = (
                os.getenv("SECLOG_ARCHIVE_DIR")
                if root is None and archive_dir is None
                else archive_dir
            )
            volume_id = (
                os.getenv("SECLOG_ARCHIVE_ID")
                if root is None and archive_dir is None
                else None
            )
            app.state.replica = Replica(db.ledger, directory, volume_id)
            app.state.setup = (
                None
                if db.run("SELECT 1 FROM users LIMIT 1").first()
                else secrets.token_urlsafe(18)
            )
        if app.state.setup:
            print("SecLog · 首次初始化码 / setup code", app.state.setup, flush=True)
        app.state.worker = start_worker(app.state.engine)
        app.state.exports = ThreadPoolExecutor(
            max_workers=3, thread_name_prefix="report"
        )
        app.state.replica.start()
        try:
            yield
        finally:
            await run_in_threadpool(app.state.exports.shutdown)
            await run_in_threadpool(app.state.worker.shutdown)
            await run_in_threadpool(app.state.replica.close)
            app.state.engine.dispose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["localhost", "127.0.0.1"],
        www_redirect=False,
    )

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse(
            {"detail": "参数缺失或格式不符，请检查必填项和字段长度"}, 422
        )

    @app.middleware("http")
    async def local(request: Request, call_next):
        h = request.headers
        if h.get("sec-fetch-site", "same-origin") not in (
            "same-origin",
            "none",
        ) or h.get("origin") not in (None, f"{request.url.scheme}://{h.get('host')}"):
            return JSONResponse({"detail": "仅允许同源请求"}, 403)
        if request.method == "POST":
            if h.get("x-seclog") != "1":
                return JSONResponse({"detail": "缺少本机请求标记"}, 403)
            limit = MAX_SIZE + 65536 if request.url.path == "/api/imports" else 32768
            size = h.get("content-length", "")
            if (
                "transfer-encoding" in h
                or not size.isdigit()
                or len(size) > 9
                or int(size) > limit
            ):
                return JSONResponse(
                    {"detail": "请使用固定长度请求，日志文件上限 20 MiB"}, 413
                )
            async with request.app.state.writes:
                response = await call_next(request)
        else:
            response = await call_next(request)
        if (
            400 <= response.status_code < 500
            and hasattr(request.state, "user")
            and (
                request.method == "POST"
                or response.status_code == 403
                or request.url.path.startswith("/api/cases/")
            )
        ):
            state = request.app.state
            actor = request.state.user["name"]
            route = getattr(request.scope.get("route"), "path", "/api")
            if (
                "cid" in request.path_params
                and str(request.path_params["cid"]).isdecimal()
            ):
                route = route.replace("{cid}", str(request.path_params["cid"])[:20])
            status = response.status_code

            def record_failure():
                with transaction(state.engine, True) as db:
                    audit(db, actor, "请求失败", route, status)

            if request.url.path == "/api/jobs" and status == 409:
                # A duplicate can coincide with publication. Do not wait for its write lock.
                state.worker.submit(record_failure)
            else:
                await run_in_threadpool(record_failure)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'",
            }
        )
        return response

    app.include_router(access_router)
    app.include_router(router)
    dist = ROOT / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True))
    return app


app = create_app()
