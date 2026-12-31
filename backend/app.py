"""FastAPI entry point — replaces the Lambda + API Gateway stack."""

import logging

from backend.config import get_settings
from backend.routes import (
    athletes,
    auth_routes,
    coach,
    imports,
    invites,
    metrics,
    plan,
    runs,
    stats,
    sync,
    telegram,
    workouts,
)
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)

    app = FastAPI(
        title="myrunstreak API",
        version="0.1.0",
        description="Backend for myrunstreak.run",
    )

    # CORS: bearer-token auth (no cookies) → "*" is safe.
    origins = (
        ["*"]
        if settings.cors_allow_origins.strip() == "*"
        else [o.strip() for o in settings.cors_allow_origins.split(",")]
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        # X-Act-As-Athlete: coach acting on an athlete's behalf (browser sends it
        # on workout reads, so it must survive CORS preflight).
        allow_headers=["Authorization", "Content-Type", "X-Api-Key", "X-Act-As-Athlete"],
        max_age=300,
    )

    @app.get("/health", tags=["meta"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(stats.router)
    app.include_router(runs.router)
    app.include_router(sync.router)
    app.include_router(auth_routes.router)
    app.include_router(metrics.router)
    app.include_router(plan.router)
    app.include_router(workouts.router)
    app.include_router(invites.router)
    app.include_router(athletes.router)
    app.include_router(athletes.me_router)
    app.include_router(coach.router)
    app.include_router(imports.router)
    app.include_router(telegram.router)

    return app


app = create_app()
