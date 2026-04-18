from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import router
from app.database import init_db
from app.tasks import start_scheduler, stop_scheduler


# Ensure application module logs (e.g., app.background) are visible in dev server output.
logging.getLogger("app").setLevel(logging.INFO)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    start_scheduler()
    try:
        yield
    finally:
        stop_scheduler()


app = FastAPI(title="Nifty Quant Engine", lifespan=lifespan)
app.include_router(router)
