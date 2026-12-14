"""FastAPI application factory, request-ID middleware, and router wiring."""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from apps.api.core.config import Settings, get_settings
from apps.api.core.exceptions import register_exception_handlers
from apps.api.core.logging import (
    clear_log_context,
    configure_logging,
    get_logger,
    set_log_context,
)
from apps.api.routers.auth import router as auth_router
from apps.api.routers.documents import router as documents_router
from apps.api.routers.health import router as health_router
from apps.api.routers.qa import router as qa_router
from apps.api.routers.tenants import router as tenants_router
from apps.api.routers.workflows import router as workflows_router

logger = get_logger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the KnowFlow AI FastAPI application."""
    active_settings = settings or get_settings()
    configure_logging(level=active_settings.LOG_LEVEL, service="api")

    application = FastAPI(
        title=active_settings.APP_NAME,
        debug=active_settings.APP_DEBUG,
        version="0.1.0",
    )

    if settings is not None:
        application.dependency_overrides[get_settings] = lambda: active_settings

    if active_settings.cors_origins_list:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=active_settings.cors_origins_list,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    @application.middleware("http")
    async def request_context_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        request_id = request.headers.get("X-Request-ID", "").strip() or str(uuid.uuid4())
        request.state.request_id = request_id
        clear_log_context()
        set_log_context(request_id=request_id)
        started_at = time.perf_counter()

        try:
            response = await call_next(request)
            duration_ms = round((time.perf_counter() - started_at) * 1000, 2)
            response.headers["X-Request-ID"] = request_id
            logger.info(
                "http_request_completed",
                extra={
                    "event": "http_request_completed",
                    "method": request.method,
                    "path": request.url.path,
                    "status_code": response.status_code,
                    "duration_ms": duration_ms,
                },
            )
            return response
        finally:
            clear_log_context()

    register_exception_handlers(application)
    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(documents_router)
    application.include_router(qa_router)
    application.include_router(tenants_router)
    application.include_router(workflows_router)
    return application


app = create_app()
