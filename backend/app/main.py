from fastapi import FastAPI, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from fastapi.responses import JSONResponse

from app.api.auth import router as auth_router
from app.api.dashboard import router as dashboard_router
from app.api.platform_admins import router as platform_admins_router
from app.api.tenants import router as tenants_router
from app.api.uploads import router as uploads_router
from app.api.users import router as users_router
from app.api.patients import router as patients_router
from app.api.encounters import router as encounters_router
from app.core.config import settings
from app.db.session import engine

app = FastAPI(
    title="AI Hospital Discharge Summary Generator API",
    description="Backend API for the hospital discharge summary platform",
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.frontend_origins),
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
)

app.include_router(auth_router)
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
