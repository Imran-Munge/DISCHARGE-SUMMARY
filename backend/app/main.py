from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

app = FastAPI(
    title="Discharge Summary API",
    version="0.1.0",
    description="Workflow API foundation. Clinical workflows are not enabled yet.",
)

# Development-only CORS. Restrict this to the deployed frontend origin before staging.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)


@app.get("/health", tags=["system"])
async def health_check() -> dict[str, str]:
    return {"status": "ok", "service": "discharge-summary-api"}
