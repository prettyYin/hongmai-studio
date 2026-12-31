from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from app.api.deps import get_db
from app.api.v1 import api_v1_router
from app.config import settings
from app.core.audit import AuditMiddleware
from app.core.scheduler import get_scheduler_status, scheduler, shutdown_scheduler, start_scheduler
from app.core.security import maybe_refresh_access_token
from app.database import engine
from app.models import Base
from app.seed import run_seed


def _ensure_clip_persona_voice_column(target_engine) -> None:
    """Idempotently add voice_embeddings JSON column to clip_personas on SQLite/MySQL."""
    try:
        cols = {c["name"] for c in inspect(target_engine).get_columns("clip_personas")}
    except Exception:
        return
    if "voice_embeddings" in cols:
        return
    dialect = target_engine.dialect.name
    ddl = (
        "ALTER TABLE clip_personas ADD COLUMN voice_embeddings JSON DEFAULT '[]'"
        if dialect == "sqlite"
        else "ALTER TABLE clip_personas ADD COLUMN voice_embeddings JSON NULL"
    )
    with target_engine.begin() as conn:
        conn.execute(text(ddl))


def _ensure_multi_platform_schema(target_engine) -> None:
    """Idempotently add multi-platform & brand permission ceiling columns on SQLite/MySQL."""
    insp = inspect(target_engine)
    dialect = target_engine.dialect.name
    table_names = set(insp.get_table_names())

    alterations: list[tuple[str, str, str]] = [
        (
            "brands",
            "restrict_permissions",
            "ALTER TABLE brands ADD COLUMN restrict_permissions BOOLEAN NOT NULL DEFAULT 0",
        ),
        (
            "brands",
            "allowed_permissions",
            (
                "ALTER TABLE brands ADD COLUMN allowed_permissions JSON DEFAULT '[]'"
                if dialect == "sqlite"
                else "ALTER TABLE brands ADD COLUMN allowed_permissions JSON NULL"
            ),
        ),
        (
            "clip_sources",
            "platform_code",
            "ALTER TABLE clip_sources ADD COLUMN platform_code VARCHAR(64) NOT NULL DEFAULT 'kuaishou'",
        ),
        (
            "clip_uploads",
            "platform_code",
            "ALTER TABLE clip_uploads ADD COLUMN platform_code VARCHAR(64) NOT NULL DEFAULT 'kuaishou'",
        ),
    ]
    for table, column, ddl in alterations:
        if table not in table_names:
            continue
        cols = {c["name"] for c in insp.get_columns(table)}
        if column in cols:
            continue
        with target_engine.begin() as conn:
            conn.execute(text(ddl))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Ensure upload directory exists
    _ = settings.upload_path

    # Ensure tables exist (safe no-op if Alembic already ran) and seed baseline data
    Base.metadata.create_all(bind=engine)
    _ensure_clip_persona_voice_column(engine)
    _ensure_multi_platform_schema(engine)
    run_seed()

    if settings.SCHEDULER_ENABLED:
        try:
            from app.jobs import register_jobs

            register_jobs(scheduler)
        except ImportError:
            pass
        start_scheduler()

    try:
        yield
    finally:
        if settings.SCHEDULER_ENABLED:
            shutdown_scheduler()


app = FastAPI(
    title=settings.APP_NAME,
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Refreshed-Token"],
)
app.add_middleware(AuditMiddleware)


@app.middleware("http")
async def sliding_jwt_refresh_middleware(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path or ""
    if path.startswith("/api/v1/") and "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-store"
    if (
        response.status_code < 400
        and path.startswith("/api/v1/")
        and not path.startswith("/api/v1/auth/login")
    ):
        auth = request.headers.get("authorization") or ""
        if auth.lower().startswith("bearer "):
            raw_token = auth[7:].strip()
            if raw_token:
                refreshed = maybe_refresh_access_token(raw_token)
                if refreshed:
                    response.headers["X-Refreshed-Token"] = refreshed
    return response

app.include_router(api_v1_router)


@app.get("/api/v1/health", tags=["health"])
def health_check(db: Session = Depends(get_db)) -> dict[str, object]:
    db_ok = False
    db_error: str | None = None
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception as exc:
        db_error = str(exc)

    return {
        "status": "ok" if db_ok else "degraded",
        "database": {"connected": db_ok, "error": db_error},
        "scheduler": get_scheduler_status(),
    }


try:
    from app.api.v1.module_routers import register_module_routers

    register_module_routers(app)
except ImportError:
    pass
