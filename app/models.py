from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, Float, ForeignKey, Index, Integer
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.sql import func


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy models."""


class ActiveExpiry(Base):
    __tablename__ = "active_expiries"

    expiry_date: Mapped[date] = mapped_column(Date, primary_key=True)
    last_updated: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    options_history: Mapped[list[OptionsHistory]] = relationship(
        "OptionsHistory",
        back_populates="active_expiry",
        passive_deletes=True,
    )


class OptionsHistory(Base):
    __tablename__ = "options_history"
    __table_args__ = (
        CheckConstraint("option_type IN ('CE', 'PE')", name="ck_options_history_option_type"),
        Index("ix_options_history_expiry_timestamp", "expiry_date", "timestamp"),
        Index("ix_options_history_expiry_strike", "expiry_date", "strike_price"),
        Index("ix_options_history_expiry_ts_strike", "expiry_date", "timestamp", "strike_price"),
    )

    id: Mapped[int] = mapped_column(BigInteger().with_variant(Integer, "sqlite"), primary_key=True, autoincrement=True)
    expiry_date: Mapped[date] = mapped_column(
        Date,
        ForeignKey("active_expiries.expiry_date", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)

    strike_price: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    option_type: Mapped[str] = mapped_column(nullable=False)

    oi: Mapped[int | None] = mapped_column(Integer)
    oi_chg_pct: Mapped[float | None] = mapped_column(Float)
    volume: Mapped[int | None] = mapped_column(Integer)
    iv: Mapped[float | None] = mapped_column(Float)
    ltp: Mapped[float | None] = mapped_column(Float)
    price_chg: Mapped[float | None] = mapped_column(Float)

    bid_qty: Mapped[int | None] = mapped_column(Integer)
    bid_price: Mapped[float | None] = mapped_column(Float)
    ask_price: Mapped[float | None] = mapped_column(Float)
    ask_qty: Mapped[int | None] = mapped_column(Integer)

    underlying_value: Mapped[float | None] = mapped_column(Float)

    delta: Mapped[float | None] = mapped_column(Float)
    gamma: Mapped[float | None] = mapped_column(Float)
    theta: Mapped[float | None] = mapped_column(Float)

    active_expiry: Mapped[ActiveExpiry] = relationship(
        "ActiveExpiry",
        back_populates="options_history",
    )
