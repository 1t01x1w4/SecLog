import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .api import router
from .db import database
from .ingest import MAX_SIZE

ROOT = Path(__file__).resolve().parents[2]


def create_app(root=None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.root = root or Path(os.environ.get("SECLOG_DATA", ROOT / "var"))
        app.state.engine = database(app.state.root)
        yield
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
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; form-action 'self'",
            }
        )
        return response

    app.include_router(router)
    dist = ROOT / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True))
    return app


app = create_app()
