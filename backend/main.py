"""FastAPI application entrypoint, CORS, unified error handlers, health check, and lifecycle."""

from __future__ import annotations

import asyncio
import sys
import types
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any


def _ensure_backend_package() -> None:
    """Allow importing ``backend.*`` whether launched from repo root or service root."""
    if "backend" in sys.modules:
        return
    pkg_dir = Path(__file__).resolve().parent
    parent_dir = pkg_dir.parent
    if (parent_dir / "backend").is_dir():
        parent_str = str(parent_dir)
        if parent_str not in sys.path:
            sys.path.insert(0, parent_str)
        return
    pkg = types.ModuleType("backend")
    pkg.__path__ = [str(pkg_dir)]
    sys.modules["backend"] = pkg


_ensure_backend_package()

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from starlette.exceptions import HTTPException as StarletteHTTPException  # noqa: E402

from backend.config import Settings, get_settings  # noqa: E402
from backend.db.database import get_database  # noqa: E402
from backend.models.api import ErrorDetail, ErrorEnvelope, HealthResponse  # noqa: E402
from backend.routes._helpers import AppError, get_app_database, get_app_settings  # noqa: E402
from backend.routes.audits import AuditPipelineBroker  # noqa: E402
from backend.routes.audits import router as audits_router  # noqa: E402
from backend.routes.benchmarks import router as benchmarks_router  # noqa: E402
from backend.routes.chat import router as chat_router  # noqa: E402
from backend.routes.projects import router as projects_router  # noqa: E402
from backend.routes.reviews import router as reviews_router  # noqa: E402


def _error_json_response(
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> JSONResponse:
    envelope = ErrorEnvelope(error=ErrorDetail(code=code, message=message, details=details or {}))
    return JSONResponse(status_code=status_code, content=envelope.model_dump())


def _http_status_to_code(status_code: int) -> str:
    mapping = {
        400: "VALIDATION_ERROR",
        404: "NOT_FOUND",
        409: "CONFLICT",
        413: "FILE_TOO_LARGE",
        422: "VALIDATION_ERROR",
        503: "SERVICE_UNAVAILABLE",
    }
    return mapping.get(status_code, "HTTP_ERROR")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure a FastAPI instance for ChainageVerify."""
    cfg = settings or get_settings()
    db_path = cfg.resolve_path(cfg.sqlite_db_path)
    database = get_database(db_path)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        await database.initialize()
        cfg.resolve_path(cfg.data_dir).mkdir(parents=True, exist_ok=True)
        yield
        broker = getattr(application.state, "audit_broker", None)
        if isinstance(broker, AuditPipelineBroker) and broker.tasks:
            for task in list(broker.tasks):
                task.cancel()
            await asyncio.gather(*list(broker.tasks), return_exceptions=True)

    app = FastAPI(
        title="ChainageVerify API",
        version="0.1.0",
        description="National Highway DPR Technical Verification & IRC Compliance API",
        lifespan=lifespan,
        telemetry={
            "tracing": False,
            "metrics": False,
            "logs": False,
            "operation_spans": False,
        },
    )
    app.state.settings = cfg
    app.state.db = database
    app.state.audit_broker = AuditPipelineBroker()

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_origin_regex=cfg.cors_origin_regex,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Disposition"],
    )

    @app.exception_handler(AppError)
    async def _handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return _error_json_response(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return _error_json_response(
            422,
            "VALIDATION_ERROR",
            "Request payload or parameter validation failed.",
            {"errors": exc.errors()},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _error_json_response(
            exc.status_code,
            _http_status_to_code(exc.status_code),
            str(exc.detail),
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(_: Request, exc: Exception) -> JSONResponse:
        return _error_json_response(
            500,
            "INTERNAL_ERROR",
            "An unexpected internal server error occurred.",
            {"exception_type": type(exc).__name__},
        )

    @app.get("/api", response_model=HealthResponse, tags=["health"])
    @app.get("/api/v1/health", response_model=HealthResponse, tags=["health"])
    async def health_check(request: Request) -> HealthResponse | JSONResponse:
        cur_settings = get_app_settings(request)
        cur_db = get_app_database(request)
        try:
            async with cur_db.connection() as conn:
                async with conn.execute("SELECT 1;") as cur:
                    await cur.fetchone()
        except Exception as exc:
            return _error_json_response(
                503,
                "DB_UNREACHABLE",
                "SQLite database connection check failed.",
                {"exception_type": type(exc).__name__},
            )
        return HealthResponse(
            status="ok",
            sqlite="connected",
            openai_key_configured=cur_settings.openai_key_configured,
        )

    app.include_router(projects_router)
    app.include_router(audits_router)
    app.include_router(reviews_router)
    app.include_router(benchmarks_router)
    app.include_router(chat_router)

    return app


app = create_app()
