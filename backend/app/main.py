from fastapi import FastAPI
from sqlalchemy import text

from app.db.session import engine

app = FastAPI(
    title="AI Hospital Discharge Summary Generator API",
    description="Backend API for the hospital discharge summary platform",
    version="0.1.0",
)


@app.get("/")
def root():
    return {
        "message": "Discharge Summary API is running",
        "status": "healthy",
    }


@app.get("/health")
def health_check():
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))

        return {
            "status": "ok",
            "database": "connected",
        }

    except Exception as error:
        return {
            "status": "error",
            "database": "disconnected",
            "detail": str(error),
        }