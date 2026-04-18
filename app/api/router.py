from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from .. import crud
from ..database import get_db
from ..schemas import AnalyticsResponse, ExpiryRead, OptionRead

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
