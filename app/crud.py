from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from .controllers import (
    get_active_expiries,
    get_analytics_graph,
    get_latest_option_chain_snapshot,
)
from .schemas import AnalyticsResponse, ExpiryRead, OptionRead


def get_first_five_active_expiries(session: Session) -> list[ExpiryRead]:
    """Return up to 5 currently active expiry dates."""

    return get_active_expiries(session, limit=5)


def get_option_chain_latest_snapshot(session: Session, expiry_date: date) -> list[OptionRead]:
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
