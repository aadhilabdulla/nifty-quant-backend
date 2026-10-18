from __future__ import annotations

import logging
import os
import secrets
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from app.api.routes import router
from app.database import init_db
from app.tasks import start_scheduler, stop_scheduler

load_dotenv()

# Ensure application module logs (e.g., app.background) are visible in dev server output.
logging.getLogger("app").setLevel(logging.INFO)

security = HTTPBasic()


def authenticate_swagger(credentials: HTTPBasicCredentials = Depends(security)) -> str:
    """Verify HTTP Basic Auth credentials for Swagger UI and OpenAPI documentation."""
    expected_username = os.getenv("SWAGGER_USERNAME", "Username")
    expected_password = os.getenv("SWAGGER_PASSWORD", "Password")

    is_username_correct = secrets.compare_digest(
        credentials.username.encode("utf8"), expected_username.encode("utf8")
    )
    is_password_correct = secrets.compare_digest(
        credentials.password.encode("utf8"), expected_password.encode("utf8")
    )

    if not (is_username_correct and is_password_correct):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Basic"},
        )
    return credentials.username


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    start_scheduler()
    try:
        yield
    finally:
        stop_scheduler()


# Initialize FastAPI with default documentation routes disabled (protected manually below)
app = FastAPI(
    title="Nifty Quant Engine",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

# Configure CORS: reads comma-separated ALLOWED_ORIGINS from environment, with local dev fallbacks.
raw_origins = os.getenv(
    "ALLOWED_ORIGINS",
    "http://localhost:3000",
)
allowed_origins = [origin.strip() for origin in raw_origins.split(",") if origin.strip()]
is_wildcard = "*" in allowed_origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if is_wildcard else allowed_origins,
    allow_credentials=not is_wildcard,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/openapi.json", include_in_schema=False)
async def get_open_api_endpoint(_: str = Depends(authenticate_swagger)):
    """Protected OpenAPI JSON specification endpoint."""
    return get_openapi(title=app.title, version="0.1.0", routes=app.routes)


@app.get("/docs", include_in_schema=False)
async def get_documentation(_: str = Depends(authenticate_swagger)):
    """Protected Swagger UI documentation endpoint."""
    return get_swagger_ui_html(openapi_url="/openapi.json", title=f"{app.title} - Swagger UI")


@app.get("/redoc", include_in_schema=False)
async def get_redoc_documentation(_: str = Depends(authenticate_swagger)):
    """Protected ReDoc documentation endpoint."""
    return get_redoc_html(openapi_url="/openapi.json", title=f"{app.title} - ReDoc")


app.include_router(router)
