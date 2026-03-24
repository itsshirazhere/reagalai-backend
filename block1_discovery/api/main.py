"""Reagal AI – FastAPI application entry point."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlmodel import SQLModel

from api.dependencies import _engine
from api.routes import config, leads, pipeline, projects, chat, websocket
from api.auth import router as auth_router
import core.models  # noqa: F401 – registers all SQLModel tables
import core.auth_models  # noqa: F401 – registers auth tables (User, OTPCode, RefreshToken)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with _engine.begin() as conn:
        await conn.run_sync(SQLModel.metadata.create_all)
    yield


app = FastAPI(
    title="Reagal AI",
    description="Sales Lead Discovery API",
    version="0.1.0",
    docs_url="/api/docs",
    redoc_url="/api/redoc",
    openapi_url="/api/openapi.json",
    lifespan=lifespan,
)

# ---------------------------------------------------------------------------
# CORS
# ---------------------------------------------------------------------------

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "*",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------

app.include_router(auth_router.router, prefix="/api")
app.include_router(leads.router, prefix="/api")
app.include_router(pipeline.router, prefix="/api")
app.include_router(config.router, prefix="/api")
app.include_router(projects.router, prefix="/api")
app.include_router(chat.router, prefix="/api")
app.include_router(websocket.router)  # WebSocket prefix is in the route itself


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------


@app.get("/health", tags=["health"])
async def health() -> dict[str, str]:
    return {"status": "ok", "service": "Reagal AI"}


@app.get("/api/health", tags=["health"])
async def api_health() -> dict[str, str]:
    return {"status": "ok", "service": "Reagal AI"}
