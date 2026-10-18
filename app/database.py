from __future__ import annotations

import os
from collections.abc import Generator

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.models import Base

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./nifty_quant.db")

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, future=True, pool_pre_ping=True, connect_args=connect_args)
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False, class_=Session)


def init_db() -> None:
    """Create database tables and composite indexes if they do not exist."""

    Base.metadata.create_all(bind=engine)

    # Ensure composite indexes exist on existing databases without manual migration tooling
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_options_history_expiry_timestamp "
                "ON options_history (expiry_date, timestamp)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_options_history_expiry_strike "
                "ON options_history (expiry_date, strike_price)"
            )
        )
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_options_history_expiry_ts_strike "
                "ON options_history (expiry_date, timestamp, strike_price)"
            )
        )


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
