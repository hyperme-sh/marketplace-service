from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse

from controlplane_api.exceptions import ForbiddenException, UnauthorizedException
from controlplane_api.logging import configure_logging
from controlplane_api.utils import get_logger
from controlplane_api.config import settings
from api.infrastructure.persistence.db_session import configure_session_maker
from controlplane_api.service_cors import add_optional_service_cors
from controlplane_api.health import router as health_router
from controlplane_api.version import router as version_router
from controlplane_db.session import normalize_database_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from marketplace_service.infrastructure.user_created_consumer import (
    build_user_created_consumer,
)
from marketplace_service.interfaces.api.routes import router as marketplace_router
from marketplace_service.middleware import MarketplaceServiceDbMiddleware

logger = get_logger(__name__)


def create_app(
    *,
    test_event_sink: list | None = None,
    service_name: str | None = None,
    accounting=None,
) -> FastAPI:

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configure_logging()
        from marketplace_service.accounting_runtime import configured
        app.state.accounting = accounting if accounting is not None else configured()
        engine = create_async_engine(normalize_database_url(settings.database_url))
        maker = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        configure_session_maker(maker)
        app.state.async_engine = engine

        if test_event_sink is None:
            user_consumer = build_user_created_consumer(settings.database_url)
            await user_consumer.start()
            app.state.event_consumer = user_consumer

        try:
            yield
        finally:
            event_consumer = getattr(app.state, "event_consumer", None)
            if event_consumer is not None:
                await event_consumer.stop()
            await engine.dispose()
            owner=app.state.accounting
            if owner is not None and hasattr(owner.backend,"aclose"):
                await owner.backend.aclose()

    app = FastAPI(
        lifespan=lifespan,
        title="spanopticon Marketplace Service",
        description="Tenant-scoped listings and purchases (RLS + Postgres events).",
        version="0.1.0",
    )

    @app.exception_handler(UnauthorizedException)
    async def _unauthorized(_: Request, ex: UnauthorizedException) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"error": ex.message},
        )

    @app.exception_handler(ForbiddenException)
    async def _forbidden(_: Request, ex: ForbiddenException) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_403_FORBIDDEN,
            content={"error": ex.message},
        )

    def custom_openapi() -> dict:
        if app.openapi_schema:
            return app.openapi_schema
        from fastapi.openapi.utils import get_openapi

        schema = get_openapi(
            title=app.title,
            version=app.version,
            description=app.description or "",
            routes=app.routes,
        )
        schema.setdefault("components", {}).setdefault("securitySchemes", {})[
            "BearerAuth"
        ] = {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "JWT",
            "description": "Keycloak access token (tenant claim + X-Tenant-ID must match)",
        }
        app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = custom_openapi

    app.add_middleware(MarketplaceServiceDbMiddleware)
    app.include_router(health_router, prefix="/api/v1")
    app.include_router(version_router)
    app.include_router(marketplace_router, prefix="/api/v1")
    add_optional_service_cors(app, env_var="MARKETPLACE_SERVICE_CORS_ORIGINS")
    logger.info("Marketplace service: middleware + /api/v1/marketplace routes + optional CORS")
    from controlplane_api.metrics import install_http_metrics

    install_http_metrics(app)
    return app


app = create_app()
