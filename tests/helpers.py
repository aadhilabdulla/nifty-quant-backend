from __future__ import annotations

from collections.abc import Generator
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import ActiveExpiry, Base, OptionsHistory


def create_test_db() -> tuple[sessionmaker[Session], any]:
    """Create an in-memory SQLite database with foreign key support enabled and StaticPool for cross-session sharing."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    # Enable foreign key constraint enforcement in SQLite
    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(bind=engine, autocommit=False, autoflush=False, class_=Session)
    return session_factory, engine


def seed_test_data(session: Session, expiry_date: date | None = None) -> date:
    """Seed test active expiry and option history rows."""
    if expiry_date is None:
        expiry_date = date(2026, 4, 30)

    expiry = ActiveExpiry(expiry_date=expiry_date)
    session.add(expiry)
    session.commit()

    base_time = datetime(2026, 4, 25, 9, 30, tzinfo=timezone.utc)

    # Two timestamps to test time-series grouping
    for t_offset in [0, 3]:
        ts = base_time + timedelta(minutes=t_offset)
        for strike in [22400, 22500, 22600]:
            # CE
            session.add(
                OptionsHistory(
                    expiry_date=expiry_date,
                    timestamp=ts,
                    strike_price=strike,
                    option_type="CE",
                    oi=1000 + strike % 1000,
                    oi_chg_pct=5.0,
                    volume=5000,
                    iv=14.0,
                    ltp=150.0,
                    price_chg=10.0,
                    bid_qty=100,
                    bid_price=149.0,
                    ask_price=151.0,
                    ask_qty=100,
                    underlying_value=22500.0,
                    delta=0.52,
                    gamma=0.001,
                    theta=-15.0,
                )
            )
            # PE
            session.add(
                OptionsHistory(
                    expiry_date=expiry_date,
                    timestamp=ts,
                    strike_price=strike,
                    option_type="PE",
                    oi=1200 + strike % 1000,
                    oi_chg_pct=-2.0,
                    volume=4000,
                    iv=14.5,
                    ltp=140.0,
                    price_chg=-8.0,
                    bid_qty=120,
                    bid_price=139.0,
                    ask_price=141.0,
                    ask_qty=120,
                    underlying_value=22500.0,
                    delta=-0.48,
                    gamma=0.001,
                    theta=-14.0,
                )
            )

    session.commit()
    return expiry_date
