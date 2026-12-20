"""FastAPI application entry point."""

import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

# Load local backend/.env without overriding variables already set in the environment.
load_dotenv(Path(__file__).resolve().parents[1] / ".env", override=False)

from app.routes.specs import router as specs_router
from app.routes.generation import router as generation_router
from app.routes.validation import router as validation_router
from app.routes.mock_testing import router as mock_testing_router

app = FastAPI(title="API Integration Builder API", version="0.1.0")
cors_origins = [
    origin.strip()
    for origin in os.getenv(
        "CORS_ORIGINS",
        "http://localhost:3000,http://127.0.0.1:3000",
    ).split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


@app.get("/health", tags=["health"])
def health() -> dict[str, str]:
    """Report that the API process is responding."""
    return {"status": "ok", "service": "api-integration-builder"}


app.include_router(specs_router)
app.include_router(generation_router)
app.include_router(validation_router)
app.include_router(mock_testing_router)
