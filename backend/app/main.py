from fastapi import FastAPI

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
    return {"status": "ok"}
