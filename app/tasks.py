from __future__ import annotations

from apscheduler.schedulers.background import BackgroundScheduler

from app.background import create_scheduler
from app.database import SessionLocal

scheduler: BackgroundScheduler | None = None


def start_scheduler() -> BackgroundScheduler:
    global scheduler
    if scheduler is None:
        scheduler = create_scheduler(SessionLocal)
    if not scheduler.running:
        scheduler.start()
    return scheduler


def stop_scheduler() -> None:
    global scheduler
    if scheduler is not None and scheduler.running:
        scheduler.shutdown(wait=False)
