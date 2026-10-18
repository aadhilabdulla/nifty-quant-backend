from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel

try:
    # Pydantic v2
    from pydantic import ConfigDict
except ImportError:  # pragma: no cover
    ConfigDict = None  # type: ignore[assignment]


class ORMBaseModel(BaseModel):
    """Base schema with SQLAlchemy ORM serialization support."""

    if ConfigDict is not None:
        model_config = ConfigDict(from_attributes=True)
    else:  # pragma: no cover
        class Config:
            orm_mode = True


class OptionBase(ORMBaseModel):
    expiry_date: date
    timestamp: datetime
    strike_price: int
    option_type: Literal["CE", "PE"]

    oi: int | None = None
    oi_chg_pct: float | None = None
    volume: int | None = None
    iv: float | None = None
    ltp: float | None = None
    price_chg: float | None = None

    bid_qty: int | None = None
    bid_price: float | None = None
    ask_price: float | None = None
    ask_qty: int | None = None

    underlying_value: float | None = None

    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None


class OptionRead(OptionBase):
    id: int


class AnalyticsPoint(ORMBaseModel):
    timestamp: datetime
    ce_value: float
    pe_value: float


class AnalyticsResponse(ORMBaseModel):
    metric: str
    strike_range: str | None = None
    data: list[AnalyticsPoint]


class ExpiryRead(ORMBaseModel):
    expiry_date: date


class PCRPoint(ORMBaseModel):
    timestamp: datetime
    pcr_value: float


class PCRResponse(ORMBaseModel):
    expiry_date: date
    data: list[PCRPoint]


class MarketSummary(ORMBaseModel):
    spot_price: float
    last_update_timestamp: datetime


class RangeSummaryLeg(ORMBaseModel):
    total_oi: int
    total_volume: int
    iv: float | None = None
    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None


class RangeSummaryPoint(ORMBaseModel):
    timestamp: datetime
    ce: RangeSummaryLeg
    pe: RangeSummaryLeg
    pcr_value: float
    total_oi: int
    total_volume: int


class RangeSummaryResponse(ORMBaseModel):
    expiry_date: date
    strike_range: str | None = None
    data: list[RangeSummaryPoint]


class MarketHoursGateResponse(ORMBaseModel):
    enforce_market_hours: bool
    is_market_open_now: bool
    status: str
    message: str
    last_cycle_result: dict[str, int] | None = None
