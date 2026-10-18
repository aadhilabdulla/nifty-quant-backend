from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import ActiveExpiry, OptionsHistory
from .schemas import (
    AnalyticsPoint,
    AnalyticsResponse,
    ExpiryRead,
    MarketSummary,
    OptionRead,
    PCRPoint,
    PCRResponse,
    RangeSummaryLeg,
    RangeSummaryPoint,
    RangeSummaryResponse,
)


def _schema_validate(schema_cls: Any, obj: Any) -> Any:
    """Support Pydantic v1 and v2 object validation from ORM rows."""

    if hasattr(schema_cls, "model_validate"):
        return schema_cls.model_validate(obj)
    return schema_cls.from_orm(obj)


def _resolve_average(weighted_sum: float | None, total_weight: int, simple_average: float | None) -> float:
    """Prefer weighted average when OI is available, otherwise fall back to simple average."""

    if total_weight > 0 and weighted_sum is not None:
        return float(weighted_sum) / float(total_weight)
    if simple_average is not None:
        return float(simple_average)
    return 0.0


def get_active_expiries(session: Session, limit: int = 5) -> list[ExpiryRead]:
    """Fetch the first N active expiries ordered by date."""

    stmt = (
        select(ActiveExpiry)
        .order_by(ActiveExpiry.expiry_date.asc())
        .limit(limit)
    )
    expiries = session.scalars(stmt).all()
    return [_schema_validate(ExpiryRead, expiry) for expiry in expiries]


def get_latest_option_chain_snapshot(session: Session, expiry_date: date) -> list[OptionRead]:
    """Return the most recent snapshot rows for a specific expiry date."""

    latest_ts_subquery = (
        select(func.max(OptionsHistory.timestamp))
        .where(OptionsHistory.expiry_date == expiry_date)
        .scalar_subquery()
    )

    snapshot_stmt = (
        select(OptionsHistory)
        .where(
            OptionsHistory.expiry_date == expiry_date,
            OptionsHistory.timestamp == latest_ts_subquery,
        )
        .order_by(OptionsHistory.strike_price.asc(), OptionsHistory.option_type.asc())
    )
    rows = session.scalars(snapshot_stmt).all()
    return [_schema_validate(OptionRead, row) for row in rows]


def get_analytics_graph(
    session: Session,
    expiry_date: date,
    metric: str = "oi",
    strike_min: int | None = None,
    strike_max: int | None = None,
) -> AnalyticsResponse:
    """Sum CE/PE metric values grouped by timestamp for charting."""

    metric_map = {
        "oi": OptionsHistory.oi,
        "oi_chg_pct": OptionsHistory.oi_chg_pct,
        "volume": OptionsHistory.volume,
        "iv": OptionsHistory.iv,
        "ltp": OptionsHistory.ltp,
        "price_chg": OptionsHistory.price_chg,
        "bid_qty": OptionsHistory.bid_qty,
        "bid_price": OptionsHistory.bid_price,
        "ask_price": OptionsHistory.ask_price,
        "ask_qty": OptionsHistory.ask_qty,
        "underlying_value": OptionsHistory.underlying_value,
        "delta": OptionsHistory.delta,
        "gamma": OptionsHistory.gamma,
        "theta": OptionsHistory.theta,
    }

    metric_column = metric_map.get(metric)
    if metric_column is None:
        allowed = ", ".join(sorted(metric_map))
        raise ValueError(f"Unsupported metric '{metric}'. Allowed: {allowed}")

    AVERAGE_METRICS = {
        "iv",
        "oi_chg_pct",
        "ltp",
        "price_chg",
        "bid_price",
        "ask_price",
        "underlying_value",
        "delta",
        "gamma",
        "theta",
    }
    agg_col = func.avg(metric_column) if metric in AVERAGE_METRICS else func.sum(metric_column)

    stmt = (
        select(
            OptionsHistory.timestamp,
            OptionsHistory.option_type,
            func.coalesce(agg_col, 0.0).label("metric_sum"),
        )
        .where(OptionsHistory.expiry_date == expiry_date)
    )

    if strike_min is not None:
        stmt = stmt.where(OptionsHistory.strike_price >= strike_min)
    if strike_max is not None:
        stmt = stmt.where(OptionsHistory.strike_price <= strike_max)

    stmt = (
        stmt.group_by(OptionsHistory.timestamp, OptionsHistory.option_type)
        .order_by(OptionsHistory.timestamp.asc())
    )

    rows = session.execute(stmt).all()

    # Build a timestamp-indexed CE/PE series for the frontend chart payload.
    grouped: dict[datetime, dict[str, float]] = defaultdict(lambda: {"CE": 0.0, "PE": 0.0})
    for timestamp, option_type, metric_sum in rows:
        if option_type in ("CE", "PE"):
            grouped[timestamp][option_type] = float(metric_sum or 0.0)

    points = [
        AnalyticsPoint(timestamp=ts, ce_value=values["CE"], pe_value=values["PE"])
        for ts, values in sorted(grouped.items(), key=lambda item: item[0])
    ]

    strike_range: str | None = None
    if strike_min is not None and strike_max is not None:
        strike_range = f"{strike_min}-{strike_max}"
    elif strike_min is not None:
        strike_range = f">={strike_min}"
    elif strike_max is not None:
        strike_range = f"<={strike_max}"

    return AnalyticsResponse(metric=metric, strike_range=strike_range, data=points)


def get_analytics_range_summary(
    session: Session,
    expiry_date: date,
    strike_min: int | None = None,
    strike_max: int | None = None,
) -> RangeSummaryResponse:
    """Aggregate CE/PE metrics for each timestamp within a strike range."""

    stmt = (
        select(
            OptionsHistory.timestamp,
            OptionsHistory.option_type,
            func.coalesce(func.sum(OptionsHistory.oi), 0).label("total_oi"),
            func.coalesce(func.sum(OptionsHistory.volume), 0).label("total_volume"),
            func.sum(func.coalesce(OptionsHistory.oi, 0) * func.coalesce(OptionsHistory.iv, 0)).label("weighted_iv_sum"),
            func.avg(OptionsHistory.iv).label("avg_iv"),
            func.sum(func.coalesce(OptionsHistory.oi, 0) * func.coalesce(OptionsHistory.delta, 0)).label("weighted_delta_sum"),
            func.avg(OptionsHistory.delta).label("avg_delta"),
            func.sum(func.coalesce(OptionsHistory.oi, 0) * func.coalesce(OptionsHistory.gamma, 0)).label("weighted_gamma_sum"),
            func.avg(OptionsHistory.gamma).label("avg_gamma"),
            func.sum(func.coalesce(OptionsHistory.oi, 0) * func.coalesce(OptionsHistory.theta, 0)).label("weighted_theta_sum"),
            func.avg(OptionsHistory.theta).label("avg_theta"),
        )
        .where(OptionsHistory.expiry_date == expiry_date)
    )

    if strike_min is not None:
        stmt = stmt.where(OptionsHistory.strike_price >= strike_min)
    if strike_max is not None:
        stmt = stmt.where(OptionsHistory.strike_price <= strike_max)

    stmt = (
        stmt.group_by(OptionsHistory.timestamp, OptionsHistory.option_type)
        .order_by(OptionsHistory.timestamp.asc())
    )

    rows = session.execute(stmt).all()

    grouped: dict[datetime, dict[str, RangeSummaryLeg]] = defaultdict(
        lambda: {
            "CE": RangeSummaryLeg(total_oi=0, total_volume=0, iv=0.0, delta=0.0, gamma=0.0, theta=0.0),
            "PE": RangeSummaryLeg(total_oi=0, total_volume=0, iv=0.0, delta=0.0, gamma=0.0, theta=0.0),
        }
    )

    for (
        timestamp,
        option_type,
        total_oi,
        total_volume,
        weighted_iv_sum,
        avg_iv,
        weighted_delta_sum,
        avg_delta,
        weighted_gamma_sum,
        avg_gamma,
        weighted_theta_sum,
        avg_theta,
    ) in rows:
        if option_type not in ("CE", "PE"):
            continue

        oi_total = int(total_oi or 0)
        volume_total = int(total_volume or 0)

        grouped[timestamp][option_type] = RangeSummaryLeg(
            total_oi=oi_total,
            total_volume=volume_total,
            iv=_resolve_average(weighted_iv_sum, oi_total, avg_iv),
            delta=_resolve_average(weighted_delta_sum, oi_total, avg_delta),
            gamma=_resolve_average(weighted_gamma_sum, oi_total, avg_gamma),
            theta=_resolve_average(weighted_theta_sum, oi_total, avg_theta),
        )

    points = []
    for timestamp in sorted(grouped.keys()):
        ce_leg = grouped[timestamp]["CE"]
        pe_leg = grouped[timestamp]["PE"]
        total_oi = ce_leg.total_oi + pe_leg.total_oi
        total_volume = ce_leg.total_volume + pe_leg.total_volume
        pcr_value = pe_leg.total_oi / ce_leg.total_oi if ce_leg.total_oi > 0 else 0.0
        points.append(
            RangeSummaryPoint(
                timestamp=timestamp,
                ce=ce_leg,
                pe=pe_leg,
                pcr_value=pcr_value,
                total_oi=total_oi,
                total_volume=total_volume,
            )
        )

    strike_range: str | None = None
    if strike_min is not None and strike_max is not None:
        strike_range = f"{strike_min}-{strike_max}"
    elif strike_min is not None:
        strike_range = f">={strike_min}"
    elif strike_max is not None:
        strike_range = f"<={strike_max}"

    return RangeSummaryResponse(expiry_date=expiry_date, strike_range=strike_range, data=points)


def get_intraday_pcr_trend(session: Session, expiry_date: date) -> PCRResponse:
    """Calculate Put-Call Ratio trend by grouping OI by timestamp."""

    stmt = (
        select(
            OptionsHistory.timestamp,
            OptionsHistory.option_type,
            func.coalesce(func.sum(OptionsHistory.oi), 0).label("oi_sum"),
        )
        .where(OptionsHistory.expiry_date == expiry_date)
        .group_by(OptionsHistory.timestamp, OptionsHistory.option_type)
        .order_by(OptionsHistory.timestamp.asc())
    )

    rows = session.execute(stmt).all()

    # Group OI by timestamp for PE and CE options
    grouped: dict[datetime, dict[str, int]] = defaultdict(lambda: {"CE": 0, "PE": 0})
    for timestamp, option_type, oi_sum in rows:
        if option_type in ("CE", "PE"):
            grouped[timestamp][option_type] = int(oi_sum or 0)

    # Calculate PCR for each timestamp
    points = []
    for timestamp in sorted(grouped.keys()):
        ce_oi = grouped[timestamp]["CE"]
        pe_oi = grouped[timestamp]["PE"]
        # Avoid division by zero
        pcr_value = pe_oi / ce_oi if ce_oi > 0 else 0.0
        points.append(PCRPoint(timestamp=timestamp, pcr_value=pcr_value))

    return PCRResponse(expiry_date=expiry_date, data=points)


def get_unique_strikes_for_expiry(session: Session, expiry_date: date) -> list[int]:
    """Return distinct strike prices for a given expiry date."""

    stmt = (
        select(OptionsHistory.strike_price)
        .where(OptionsHistory.expiry_date == expiry_date)
        .distinct()
        .order_by(OptionsHistory.strike_price.asc())
    )

    strikes = session.scalars(stmt).all()
    return list(strikes)


def get_latest_market_summary(session: Session) -> MarketSummary:
    """Fetch the latest underlying spot price and timestamp from the most recent snapshot."""

    stmt = (
        select(OptionsHistory.underlying_value, OptionsHistory.timestamp)
        .where(OptionsHistory.underlying_value.is_not(None))
        .order_by(OptionsHistory.timestamp.desc())
        .limit(1)
    )

    row = session.execute(stmt).first()
    if row is None or row[0] is None:
        raise ValueError("No market data available")

    return MarketSummary(spot_price=float(row[0]), last_update_timestamp=row[1])
