from __future__ import annotations

from datetime import date

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from .. import crud
from ..background import (
    _is_market_hours_ist,
    get_market_hours_enforcement,
    run_nifty_quant_cycle,
    set_market_hours_enforcement,
    toggle_market_hours_enforcement,
)
from ..database import SessionLocal, get_db
from ..schemas import (
    AnalyticsResponse,
    ExpiryRead,
    MarketHoursGateResponse,
    MarketSummary,
    OptionRead,
    PCRResponse,
    RangeSummaryResponse,
)

router = APIRouter(prefix="/api", tags=["nifty-quant"])


def _parse_strike_range(strike_range: str | None) -> tuple[int | None, int | None]:
    """Parse strike_range query like '22000-22500', '>=22000', '<=22500'."""

    if not strike_range:
        return None, None

    value = strike_range.strip().replace(" ", "")

    if "-" in value:
        left, right = value.split("-", 1)
        try:
            low = int(left)
            high = int(right)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid strike_range format") from exc
        if low > high:
            raise HTTPException(status_code=422, detail="strike_range low must be <= high")
        return low, high

    if value.startswith(">="):
        try:
            return int(value[2:]), None
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid strike_range format") from exc

    if value.startswith("<="):
        try:
            return None, int(value[2:])
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid strike_range format") from exc

    raise HTTPException(
        status_code=422,
        detail="strike_range must be 'min-max', '>=min', or '<=max'",
    )


@router.get("/expiries", response_model=list[ExpiryRead])
def get_expiries(db: Session = Depends(get_db)) -> list[ExpiryRead]:
    return crud.get_first_five_active_expiries(db)


@router.get("/expires", response_model=list[ExpiryRead], include_in_schema=False)
def get_expires_alias(db: Session = Depends(get_db)) -> list[ExpiryRead]:
    return crud.get_first_five_active_expiries(db)


@router.get("/chain/{expiry_date}", response_model=list[OptionRead])
def get_chain_for_expiry(expiry_date: date, db: Session = Depends(get_db)) -> list[OptionRead]:
    return crud.get_option_chain_latest_snapshot(db, expiry_date)


@router.get("/chain/{expiry_date}/latest", response_model=list[OptionRead])
def get_latest_chain_for_expiry(expiry_date: date, db: Session = Depends(get_db)) -> list[OptionRead]:
    return crud.get_latest_option_chain(db, expiry_date)


@router.get("/analytics/graph", response_model=AnalyticsResponse)
def get_analytics_graph(
    expiry_date: date = Query(...),
    metric: str = Query("oi"),
    strike_range: str | None = Query(None),
    db: Session = Depends(get_db),
) -> AnalyticsResponse:
    strike_min, strike_max = _parse_strike_range(strike_range)
    try:
        return crud.get_analytics_chart_data(
            session=db,
            expiry_date=expiry_date,
            metric=metric,
            strike_min=strike_min,
            strike_max=strike_max,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/analytics/range-summary", response_model=RangeSummaryResponse)
def get_analytics_range_summary(
    expiry_date: date = Query(...),
    strike_range: str = Query(...),
    db: Session = Depends(get_db),
) -> RangeSummaryResponse:
    """Aggregate OI, volume, IV, Greeks, and PCR within a strike range."""

    strike_min, strike_max = _parse_strike_range(strike_range)
    try:
        return crud.get_analytics_range_summary_data(
            session=db,
            expiry_date=expiry_date,
            strike_min=strike_min,
            strike_max=strike_max,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/pcr/{expiry_date}", response_model=PCRResponse)
def get_pcr_trend(
    expiry_date: date,
    db: Session = Depends(get_db),
) -> PCRResponse:
    """Get intraday Put-Call Ratio trend for a specific expiry date."""
    try:
        return crud.get_pcr_trend_data(session=db, expiry_date=expiry_date)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/strikes/{expiry_date}", response_model=list[int])
def get_strikes(
    expiry_date: date,
    db: Session = Depends(get_db),
) -> list[int]:
    """Get unique strike prices for a specific expiry date."""
    return crud.get_strikes_list(session=db, expiry_date=expiry_date)


@router.get("/summary", response_model=MarketSummary)
def get_market_summary(db: Session = Depends(get_db)) -> MarketSummary:
    """Get current market summary with latest spot price and timestamp."""
    try:
        return crud.get_market_summary_data(session=db)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/market-hours-gate", response_model=MarketHoursGateResponse)
def manage_market_hours_gate(
    enabled: bool | None = Query(
        None,
        description="Set market-hours restriction: true = ON (only fetch 09:15-15:30 IST Mon-Fri), false = OFF (fetch anytime). If omitted, toggles the state.",
    ),
    run_now: bool = Query(
        False,
        description="If true, immediately triggers an ingestion cycle right now.",
    ),
) -> MarketHoursGateResponse:
    """Turn market-hours restriction on/off, or toggle it."""
    if enabled is not None:
        current_enforced = set_market_hours_enforcement(enabled)
    else:
        current_enforced = toggle_market_hours_enforcement()

    is_open = _is_market_hours_ist()
    last_result = None
    if run_now:
        last_result = run_nifty_quant_cycle(SessionLocal)

    if current_enforced:
        status = "ENFORCED"
        message = (
            "Market-hours gate is ON. Ingestion only runs during market hours (09:15-15:30 IST, Mon-Fri)."
            + (" (Market is currently OPEN)" if is_open else " (Market is currently CLOSED)")
        )
    else:
        status = "BYPASSED"
        message = (
            "Market-hours gate is OFF (Bypassed). Ingestion will fetch data from NSE even outside market hours."
        )

    return MarketHoursGateResponse(
        enforce_market_hours=current_enforced,
        is_market_open_now=is_open,
        status=status,
        message=message,
        last_cycle_result=last_result,
    )


@router.get("/toggle-market-hours", response_model=MarketHoursGateResponse, include_in_schema=False)
def toggle_market_hours_alias(
    enabled: bool | None = Query(None),
    run_now: bool = Query(False),
) -> MarketHoursGateResponse:
    """Convenience alias to turn market-hours restriction on/off or toggle."""
    return manage_market_hours_gate(enabled=enabled, run_now=run_now)


@router.get("/market-hours-status", response_model=MarketHoursGateResponse)
def get_market_hours_status() -> MarketHoursGateResponse:
    """Check whether market-hours restriction is currently enforced or bypassed."""
    enforced = get_market_hours_enforcement()
    is_open = _is_market_hours_ist()
    status = "ENFORCED" if enforced else "BYPASSED"
    message = (
        "Market-hours gate is ON. Ingestion only runs during market hours."
        if enforced
        else "Market-hours gate is OFF (Bypassed). Ingestion will fetch data even outside market hours."
    )
    return MarketHoursGateResponse(
        enforce_market_hours=enforced,
        is_market_open_now=is_open,
        status=status,
        message=message,
        last_cycle_result=None,
    )


@router.get("/trigger-ingest")
def trigger_ingest() -> dict[str, Any]:
    """Manually trigger one ingest cycle immediately."""
    result = run_nifty_quant_cycle(SessionLocal)
    return {
        "status": "success",
        "result": result,
    }
