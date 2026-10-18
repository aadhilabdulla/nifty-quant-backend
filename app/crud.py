from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from .controllers import (
    get_active_expiries,
    get_analytics_graph,
    get_analytics_range_summary,
    get_intraday_pcr_trend,
    get_latest_market_summary,
    get_latest_option_chain_snapshot,
    get_unique_strikes_for_expiry,
)
from .schemas import AnalyticsResponse, ExpiryRead, MarketSummary, OptionRead, PCRResponse, RangeSummaryResponse


def get_first_five_active_expiries(session: Session) -> list[ExpiryRead]:
    """Return up to 5 currently active expiry dates."""

    return get_active_expiries(session, limit=5)


def get_option_chain_latest_snapshot(session: Session, expiry_date: date) -> list[OptionRead]:
    """Return latest chain snapshot rows for an expiry date."""

    return get_latest_option_chain_snapshot(session, expiry_date)


def get_latest_option_chain(session: Session, expiry_date: date) -> list[OptionRead]:
    """Return latest chain snapshot rows for an expiry date."""

    return get_latest_option_chain_snapshot(session, expiry_date)


def get_analytics_chart_data(
    session: Session,
    expiry_date: date,
    metric: str,
    strike_min: int | None,
    strike_max: int | None,
) -> AnalyticsResponse:
    """Return timestamp-wise CE/PE summed analytics data."""

    return get_analytics_graph(
        session=session,
        expiry_date=expiry_date,
        metric=metric,
        strike_min=strike_min,
        strike_max=strike_max,
    )


def get_analytics_range_summary_data(
    session: Session,
    expiry_date: date,
    strike_min: int | None,
    strike_max: int | None,
) -> RangeSummaryResponse:
    """Return strike-range aggregated analytics for CE/PE legs."""

    return get_analytics_range_summary(
        session=session,
        expiry_date=expiry_date,
        strike_min=strike_min,
        strike_max=strike_max,
    )


def get_pcr_trend_data(session: Session, expiry_date: date) -> PCRResponse:
    """Return intraday Put-Call Ratio trend data."""

    return get_intraday_pcr_trend(session, expiry_date)


def get_strikes_list(session: Session, expiry_date: date) -> list[int]:
    """Return unique strike prices for an expiry date."""

    return get_unique_strikes_for_expiry(session, expiry_date)


def get_market_summary_data(session: Session) -> MarketSummary:
    """Return current market summary with spot price and timestamp."""

    return get_latest_market_summary(session)
