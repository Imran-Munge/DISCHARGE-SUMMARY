import asyncio
import logging
import re
import time
from contextlib import asynccontextmanager
from threading import Event, Thread
from uuid import uuid4

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from app.api.auth import router as auth_router
from app.api.batches import router as batches_router
from app.api.dashboard import router as dashboard_router
from app.api.platform_admins import router as platform_admins_router
from app.api.tenants import router as tenants_router
from app.api.uploads import router as uploads_router
from app.api.users import router as users_router
from app.api.patients import router as patients_router
from app.api.encounters import router as encounters_router
from app.core.config import settings
from app.core.performance import reset_request_id, set_request_id
from app.db.session import engine

logger = logging.getLogger("app.performance")


_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_SLOW_REQUEST_MS = 500.0

@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Run the durable batch consumer with the API as a safe deployment fallback.

    PostgreSQL SKIP LOCKED and per-item leases prevent duplicate processing if a
    dedicated worker service is also running or the API has multiple replicas.
    """
    worker_stop = Event()
    worker_thread = None
    if settings.BATCH_PROCESSING_WORKER_ENABLED and settings.APP_ENV.lower() != "test":
        from app.services.batch_processing_worker import run_worker

        worker_thread = Thread(
            target=run_worker,
            args=(worker_stop,),
            name="batch-processing-worker",
            daemon=True,
        )
        worker_thread.start()
        logging.getLogger("batch_processing_worker").info(
            "batch worker launched from API lifespan"
        )
    try:
        yield
    finally:
        if worker_thread is not None:
            worker_stop.set()
            await asyncio.to_thread(worker_thread.join, timeout=10)


app = FastAPI(
    title="AI Hospital Discharge Summary Generator API",
    description="Backend API for the hospital discharge summary platform",
    version="0.1.0",
    lifespan=lifespan,
)


@app.exception_handler(ProgrammingError)
async def database_schema_error_handler(_request: Request, exc: ProgrammingError):
    """Return a safe, actionable response when a database table is missing."""
    original_error = getattr(exc, "orig", None)
    sqlstate = getattr(original_error, "sqlstate", None) or getattr(original_error, "pgcode", None)
    if sqlstate == "42P01":
        logger.error("database_schema_incomplete error_type=%s", type(original_error).__name__)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "detail": {
                    "code": "DATABASE_SCHEMA_INCOMPLETE",
                    "message": (
                        "The batch workspace database setup is incomplete. "
                        "Apply the latest backend database recovery and try again."
                    ),
                }
            },
        )
    logger.exception("database_query_failed error_type=%s", type(original_error).__name__)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"detail": "The database request could not be completed."},
    )


@app.middleware("http")
async def request_performance_middleware(request, call_next):
    supplied_id = request.headers.get("x-request-id", "")
    request_id = supplied_id if _REQUEST_ID.fullmatch(supplied_id) else str(uuid4())
    request.state.request_id = request_id
    request_id_token = set_request_id(request_id)
    started_at = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        response.headers["X-Request-ID"] = request_id
        return response
    except Exception as exc:
        logger.error(
            "api_request_failure method=%s route=%s error_type=%s request_id=%s",
            request.method,
            _route_template(request),
            type(exc).__name__,
            request_id,
        )
        raise
    finally:
        duration_ms = (time.perf_counter() - started_at) * 1000
        if duration_ms >= _SLOW_REQUEST_MS or status_code >= 500:
            logger.warning(
                "api_request method=%s route=%s status_code=%d duration_ms=%.2f request_id=%s%s",
                request.method,
                _route_template(request),
                status_code,
                duration_ms,
                request_id,
                _pool_snapshot() if duration_ms >= _SLOW_REQUEST_MS else "",
            )
        else:
            logger.debug(
                "api_request method=%s route=%s status_code=%d duration_ms=%.2f request_id=%s",
                request.method,
                _route_template(request),
                status_code,
                duration_ms,
                request_id,
            )
        reset_request_id(request_id_token)


def _route_template(request) -> str:
    route = request.scope.get("route")
    return getattr(route, "path", "unmatched")


def _pool_snapshot() -> str:
    """Read local SQLAlchemy pool counters without issuing a database query."""
    pool = engine.pool
    try:
        size = pool.size()
        checked_out = pool.checkedout()
        overflow = pool.overflow()
    except (AttributeError, NotImplementedError):
        return " pool_metrics=unavailable"
    return f" pool_size={size} pool_checked_out={checked_out} pool_overflow={overflow}"

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.frontend_origins),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
)

# GZip compression for JSON API responses.
# Minimum size of 500 bytes avoids compressing tiny responses where overhead exceeds savings.
# Excludes already-compressed content (images, PDFs, DOCX) via FastAPI's default behavior.
# Streaming responses and file downloads are not compressed.
app.add_middleware(GZipMiddleware, minimum_size=500)


@app.middleware("http")
async def apply_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault(
        "Permissions-Policy",
        "camera=(), microphone=(), geolocation=()",
    )
    response.headers.setdefault(
        "Content-Security-Policy",
        "frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
    )
    if settings.APP_ENV.lower() == "production" and request.url.scheme == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response


app.include_router(auth_router)
app.include_router(batches_router)
app.include_router(dashboard_router)
app.include_router(platform_admins_router)
app.include_router(tenants_router)
app.include_router(uploads_router)
app.include_router(users_router)
app.include_router(patients_router)
app.include_router(encounters_router)


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request, exc: RequestValidationError):
    # Never echo submitted values: validation errors can contain passwords or patient data.
    errors = []
    for error in exc.errors():
        location = error.get("loc", ())
        field = str(location[-1]) if location else "request"
        error_type = str(error.get("type", "invalid"))
        context = error.get("ctx") or {}
        message = str(error.get("msg", "Invalid value"))
        if error_type == "missing":
            message = "This field is required."
        elif error_type == "string_too_short":
            message = f"Must be at least {context.get('min_length', 'the required')} characters."
        elif error_type == "string_too_long":
            message = f"Must be no more than {context.get('max_length', 'the allowed')} characters."
        elif error_type == "string_pattern_mismatch":
            message = "Use the required format; unsupported characters are not allowed."
        elif field == "email" and error_type == "value_error":
            message = "Enter a valid email address."
        elif error_type in {"string_type", "value_error"}:
            message = "Enter a valid value."
        errors.append({"field": field, "message": message, "code": error_type})
    return JSONResponse(status_code=422, content={"detail": errors})


@app.get("/")
def root():
    return {
        "message": "Discharge Summary API is running",
        "status": "healthy",
    }


@app.get("/health/live")
def liveness_check():
    # Keep orchestrator liveness probes independent of database availability.
    return {"status": "ok"}


@app.get("/health/ready")
@app.get("/health")
def health_check():
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))

        return {
            "status": "ok",
            "database": "connected",
        }

    except Exception:
        # Avoid returning driver/connection details that may expose deployment metadata.
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "error", "database": "disconnected"},
        )
